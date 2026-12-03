"""Write the selected personal cards as Anki UTF-8 text and a ready-to-import deck."""
import csv
import hashlib
import html
import itertools
import re
import sqlite3
import zipfile
from contextlib import closing

import genanki
from fastapi import HTTPException


NOTE_TYPE = "StudyVault 问答"
DECK_NAME = "StudyVault"
MODEL_ID = 1774963021
DECK_ID = 1774963022
MODEL_VERSION = 1740000000

# Check both owners even when an old backup contains a bookmark on someone
# else's conversation or another user's card on this message.
SELECTED_CARDS = """ FROM topic_folder f
    JOIN topic_folder_message fm ON fm.folder_id=f.folder_id
    JOIN message m ON m.message_id=fm.message_id
    JOIN conversation c ON c.conversation_id=m.conversation_id AND c.owner_id=f.owner_id
    JOIN review_card r ON r.message_id=m.message_id AND r.owner_id=f.owner_id """
SCOPE = " WHERE f.folder_id=:folder AND f.owner_id=:owner "


def assign_keys(db, owner, folder_id):
    params = {"folder":folder_id,"owner":owner}
    db.execute("""INSERT INTO study_source_identity(source_key,review_card_id)
        SELECT lower(hex(randomblob(16))),r.review_card_id""" + SELECTED_CARDS + SCOPE + """
        AND NOT EXISTS (SELECT 1 FROM study_source_identity s WHERE s.review_card_id=r.review_card_id)""",params)
    db.execute("""INSERT INTO anki_card_revision(review_card_id,modified)
        SELECT r.review_card_id,unixepoch()""" + SELECTED_CARDS + SCOPE + """
        AND NOT EXISTS (SELECT 1 FROM anki_card_revision v WHERE v.review_card_id=r.review_card_id)""",params)


def literal_field(value):
    # Anki recognizes its own bracketed media/LaTeX syntax even in ordinary
    # HTML fields. Encode brackets to keep study material literal.
    value = value.replace("\r\n","\n").replace("\r","\n")
    escaped = html.escape(value,quote=False).replace("[","&#91;").replace("\t","&#9;")
    return re.sub(r"[\x00-\x08\x0b-\x1f]",lambda match:f"&#{ord(match[0])};",escaped).replace("\n","<br>")


def check_active(stopped):
    if stopped is not None and stopped.is_set():
        raise HTTPException(499,"导出已取消")


def chunks(reader, stopped):
    while block := reader.read(65536):
        check_active(stopped)
        yield block


def write_files(db, owner, folder_id, directory, stopped):
    rows = db.execute("""SELECT r.question,r.answer,s.source_key,v.modified""" + SELECTED_CARDS + """
        JOIN study_source_identity s ON s.review_card_id=r.review_card_id
        JOIN anki_card_revision v ON v.review_card_id=r.review_card_id""" + SCOPE + """
        ORDER BY fm.message_id""",{"folder":folder_id,"owner":owner})
    first = rows.fetchone()
    if first is None:
        return 0,[]
    model = genanki.Model(MODEL_ID,NOTE_TYPE,
        fields=[{"name":"StudyVaultID"},{"name":"问题"},{"name":"答案"}],sort_field_index=1,
        templates=[{"name":"问答","qfmt":'{{问题}}',"afmt":'{{FrontSide}}<hr id="answer">{{答案}}'}],
        css='.card { font-family: sans-serif; font-size: 20px; text-align: left; white-space: pre-wrap; overflow-wrap: anywhere; }')
    deck = genanki.Deck(DECK_ID,DECK_NAME)
    deck.add_model(model)
    id_gen = itertools.count(MODEL_VERSION*1000)
    text_path,db_path,package_path = (directory/name for name in ("cards.txt","collection.anki2","StudyVault.apkg"))
    with text_path.open("w",encoding="utf-8",newline="") as textfile, closing(sqlite3.connect(db_path)) as collection:
        textfile.write(f"#separator:Tab\n#html:true\n#notetype:{NOTE_TYPE}\n#deck:{DECK_NAME}\n"
                       "#guid column:4\n#columns:StudyVaultID\t问题\t答案\tGUID\n")
        writer = csv.writer(textfile,delimiter="\t",lineterminator="\n")
        cursor = collection.cursor()
        genanki.Package(deck).write_to_db(cursor,MODEL_VERSION,id_gen)
        count = 0
        for card in itertools.chain((first,),rows):
            check_active(stopped)
            token = hashlib.sha256(b"StudyVault/Anki/v1\0"+bytes.fromhex(card["source_key"])).hexdigest()
            fields = ["sv-"+token[:32],literal_field(card["question"]),literal_field(card["answer"])]
            note = genanki.Note(model=model,fields=fields,guid=genanki.guid_for(fields[0]))
            writer.writerow([*fields,note.guid])
            note.write_to_db(cursor,card["modified"],DECK_ID,id_gen)
            count += 1
        collection.commit()
    # A deterministic inner ZIP allows a preview fingerprint to bind the exact
    # downloaded bytes, independently of the user's clock and temporary path.
    with zipfile.ZipFile(package_path,"w") as deck_file:
        member = zipfile.ZipInfo("collection.anki2")
        member.create_system = 0
        member.compress_type = zipfile.ZIP_DEFLATED
        with db_path.open("rb") as reader, deck_file.open(member,"w") as output:
            for block in chunks(reader,stopped):
                output.write(block)
        media = zipfile.ZipInfo("media")
        media.create_system = 0
        deck_file.writestr(media,b"{}")
    return count,[text_path,package_path]
