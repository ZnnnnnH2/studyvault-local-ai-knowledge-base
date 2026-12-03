"""Find an original message inside one personal topic folder."""
import hashlib
import re


WIDE_ASCII = re.compile(r"[\u3000\uff01-\uff5e]")
WIDTH_MAP = {code: code - 0xfee0 for code in range(0xff01, 0xff5f)} | {0x3000: 0x20}
MEMBERS = """FROM topic_folder_message fm JOIN message m USING(message_id)
    JOIN conversation c USING(conversation_id)"""
VISIBLE = " WHERE fm.folder_id=? AND c.owner_id=?"
COURSE = " JOIN course co USING(course_id)"


def fold_width(value):
    # Every translated code point stays one code point. Match spans still refer
    # to the original spelling, including adjacent supplementary characters.
    return value.translate(WIDTH_MAP) if WIDE_ASCII.search(value) else value


class Literal:
    def __init__(self, query):
        self.query = fold_width(query)
        self.pattern = re.compile(re.escape(self.query), re.IGNORECASE) if self.query.lower()!=self.query.upper() else None
        # Only a full-width counterpart of a query character can introduce a
        # new match. Chinese-only queries can search the original text directly.
        chars = {c for c in self.query if " " <= c <= "~"}
        if self.pattern:
            equivalents = re.compile("["+re.escape(self.query)+"]",re.IGNORECASE)
            chars.update(chr(code) for code in range(32,127) if equivalents.fullmatch(chr(code)))
        wide = "".join(chr(0x3000 if c==" " else ord(c)+0xfee0) for c in chars)
        self.relevant_width = re.compile("["+re.escape(wide)+"]") if wide else None

    def span(self, text):
        value = text.translate(WIDTH_MAP) if self.relevant_width and self.relevant_width.search(text) else text
        if self.pattern:
            match = self.pattern.search(value)
            return match.span() if match else None
        start = value.find(self.query)
        return None if start < 0 else (start, start + len(self.query))

    def includes(self, title, content):
        return self.span(title) is not None or self.span(content) is not None


def excerpt(text, span, clip=False):
    start, end = span
    left, right = (max(0,start-90), min(len(text),end+170)) if clip else (0,len(text))
    return {"before":text[left:start], "match":text[start:end], "after":text[end:right],
            "leading_cut":left>0, "trailing_cut":right<len(text)}


def read(db, folder, owner, limit, offset, q="", course_id=None):
    args = [folder["folder_id"], owner]
    courses = [dict(r) for r in db.execute("SELECT c.course_id,co.course_name,COUNT(*) message_count "+MEMBERS+COURSE+VISIBLE+
                " GROUP BY c.course_id,co.course_name ORDER BY co.course_name,c.course_id", args)]
    all_count = sum(c["message_count"] for c in courses)
    conditions = VISIBLE
    total = all_count
    if course_id is not None:
        conditions += " AND c.course_id=?"
        args.append(course_id)
        total = next((c["message_count"] for c in courses if c["course_id"] == course_id), 0)
    query = Literal(q.strip()) if q.strip() else None
    if query and total:
        direct = query.pattern is None and query.relevant_width is None
        # A consecutive Han substring survives every supported case/width
        # transformation. SQLite can cheaply rule out non-candidates before
        # full matching for mixed queries such as "ICP 条件下推".
        literal = query.query if direct else max(re.findall(r"[\u3400-\u9fff]{2,}",query.query),key=len,default="")
        if literal:
            conditions += " AND (instr(c.title,?)>0 OR instr(m.content,?)>0)"
            args.extend((literal,literal))
        if not direct:
            db.create_function("sv_folder_includes", 2, query.includes, deterministic=True)
            conditions += " AND sv_folder_includes(c.title,m.content)"
        total = db.execute("SELECT COUNT(*) "+MEMBERS+conditions, args).fetchone()[0]
    offset = min(offset, (total-1)//limit*limit) if total else 0
    result = {**dict(folder), "items": [], "total": total, "all_count": all_count, "courses": courses,
              "offset": offset, "limit": limit}
    if not total:
        return result
    body = "m.content raw_text" if query else "substr(m.content,1,420) excerpt"
    rows = db.execute(f"""SELECT m.message_id,m.seq_no,m.speaker,{body},c.title,c.conversation_id,co.course_name,fm.added_at,
        EXISTS(SELECT 1 FROM archived_conversation ac WHERE ac.conversation_id=c.conversation_id) archived """+MEMBERS+COURSE+conditions+
        " ORDER BY fm.added_at DESC,fm.message_id DESC LIMIT ? OFFSET ?", [*args,limit,offset])
    for row in rows:
        item = dict(row)
        if query:
            text = item.pop("raw_text")
            title_hit, body_hit = query.span(item["title"]), query.span(text)
            item["title_hit"] = excerpt(item["title"], title_hit) if title_hit else None
            fragment = excerpt(text, body_hit, clip=True) if body_hit else None
            if fragment:
                fragment.update(start=body_hit[0],end=body_hit[1],fingerprint=hashlib.sha256(text.encode()).hexdigest())
            item["content_hit"] = fragment
            item["excerpt"] = fragment["before"]+fragment["match"]+fragment["after"] if fragment else text[:420]
        result["items"].append(item)
    return result
