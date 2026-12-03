"""Test exported packages and text through the official Anki importer and scheduler.

uv run --group dev --with anki==26.9.5 python tests/anki_interop_check.py
"""
import html
import json
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from anki import import_export_pb2 as exchange, scheduler_pb2
from anki.collection import Collection

import app
from test_study_packet_anki import AnkiPacketTest, ANSWER


def read_apkg(collection,directory):
    request=exchange.ImportAnkiPackageRequest(package_path=str(directory/"StudyVault.apkg"),
                                               options=exchange.ImportAnkiPackageOptions())
    return collection.import_anki_package(request).log


def read_text(collection,directory):
    path=str(directory/"cards.txt")
    meta=collection.get_csv_metadata(path,None)
    assert meta.is_html and meta.guid_column==4 and list(meta.column_labels)==["StudyVaultID","问题","答案","GUID"],meta
    assert meta.global_notetype.id==collection.models.by_name("StudyVault 问答")["id"],meta
    assert meta.dupe_resolution==exchange.CsvMetadata.UPDATE,meta
    return collection.import_csv(exchange.ImportCsvRequest(path=path,metadata=meta)).log


def save_export(case,directory,base=None):
    _,files=case.export(base)
    for name in ("cards.txt","StudyVault.apkg"):
        (directory/name).write_bytes(files["anki/"+name])
    return case.rows(files)


def schedule(collection,cid):
    card=collection.get_card(cid)
    return card.id,card.nid,card.type,card.queue,card.due,card.ivl,card.reps


def check(case,directory):
    rows=save_export(case,directory)
    # A text-only user can create the three-field type in Anki's note-type
    # editor and import directly, without installing our package first.
    text_col=Collection(str(directory/"text-only.anki2"))
    try:
        model=text_col.models.new("StudyVault 问答")
        for name in ("StudyVaultID","问题","答案"):
            text_col.models.add_field(model,text_col.models.new_field(name))
        template=text_col.models.new_template("问答")
        template.update(qfmt="{{问题}}",afmt='{{FrontSide}}<hr id="answer">{{答案}}')
        text_col.models.add_template(model,template)
        text_col.models.add(model)
        text_col.decks.id("StudyVault")
        added=read_text(text_col,directory)
        assert len(added.new)==text_col.card_count()==2
        assert len(read_text(text_col,directory).duplicate)==2
        crossover=read_apkg(text_col,directory)
        # Anki recognizes the GUIDs but sees the manually-created type as a
        # different model. It reports that instead of making duplicate cards.
        assert text_col.card_count()==2 and len(crossover.conflicting)==2,crossover
    finally:
        text_col.close()
    col=Collection(str(directory/"fresh.anki2"))
    try:
        assert col.note_count()==0 and col.models.by_name("StudyVault 问答") is None
        first=read_apkg(col,directory)
        assert col.note_count()==col.card_count()==2
        assert len(first.new)==2,first
        assert len(read_apkg(col,directory).duplicate)==2
        assert len(read_text(col,directory).duplicate)==2
        deck=col.decks.by_name("StudyVault")
        col.decks.select(deck["id"])
        queued=col.sched.get_queued_cards().cards[0]
        card=col.get_card(queued.card.id)
        note=card.note()
        assert '<script>' not in card.question() and '&lt;script&gt;&amp;' in card.question()
        assert '<br>' in card.answer() and '[sound:' not in card.answer()
        assert html.unescape(note["答案"].replace("<br>","\n"))==ANSWER
        card.start_timer()
        col.sched.answer_card(col.sched.build_answer(card=card,states=queued.states,rating=scheduler_pb2.CardAnswer.EASY))
        study_state=schedule(col,card.id)
        assert study_state[-1]==1 and study_state[-2]>0,study_state
        mid=next(i+1 for i,row in enumerate(rows) if row[0]==note["StudyVaultID"])

        def update(q,a):
            with app.connect() as db:
                db.execute("UPDATE review_card SET question=?,answer=? WHERE owner_id=1 AND message_id=?",(q,a,mid))
            save_export(case,directory)

        update("外键复核（一）","新答案：仍关联原来的练习卡。")
        changed=read_apkg(col,directory)
        assert len(changed.updated)==1 and col.get_note(note.id)["问题"]=="外键复核（一）",changed
        assert schedule(col,card.id)==study_state
        update("外键复核（二）","第二次修订\n仍保留复习进度")
        changed=read_text(col,directory)
        assert col.get_note(note.id)["问题"]=="外键复核（二）",changed
        changed_text=len(changed.updated)+len(changed.first_field_match)
        assert changed_text==1,changed
        assert schedule(col,card.id)==study_state and col.note_count()==col.card_count()==2
        assert len(read_text(col,directory).duplicate)==2
        # A partially overlapping folder includes one previously learned card
        # and one wholly new card. Anki must reconcile both forms of identity.
        with app.connect() as db:
            other=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'第二次专题','overlap')").lastrowid
            db.executemany("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)",((other,mid),(other,3)))
        save_export(case,directory,f"/api/study-packets/{other}")
        overlapping=read_apkg(col,directory)
        assert len(overlapping.new)==1 and col.note_count()==col.card_count()==3,overlapping
        assert schedule(col,card.id)==study_state
        assert len(read_text(col,directory).duplicate)==2
        return {"anki":version("anki"),"fresh_package_notes":len(first.new),"fresh_text_notes":len(added.new),
                "distinct_same_question_cards":2,
                "apkg_updates":1,"text_updates":changed_text,"review_count_after_reimports":study_state[-1],
                "interval_days_after_reimports":study_state[-2],"new_from_overlapping_folder":len(overlapping.new),
                "final_notes":col.note_count(),"final_cards":col.card_count()}
    finally:
        col.close()


if __name__=="__main__":
    fixture=AnkiPacketTest()
    try:
        fixture.setUp()
        with tempfile.TemporaryDirectory(prefix="studyvault-official-anki-") as temporary:
            print(json.dumps(check(fixture,Path(temporary)),ensure_ascii=False))
    finally:
        fixture.doCleanups()
