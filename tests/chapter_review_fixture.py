"""Synthetic outline fixture with same-title chapters and independent evidence fields."""
import app
from support import write_bundle

CHAPTERS = [{"chapter_no": 31, "title": "习题课", "keywords": ["栅栏", "云杉", "foreign key"]},
            {"chapter_no": 32, "title": "习题课", "keywords": ["飞雪", "桦林", "消息标记"]}]
SOURCE = "课程组第六周教学计划.md"


def seed(directory):
    app.restore_bundled(*write_bundle(directory, 36))
    with app.connect() as db:
        course = db.execute("SELECT course_id FROM course WHERE course_code='OS'").fetchone()[0]
        db.execute("""UPDATE conversation SET course_id=?,title='课堂样本 '||conversation_id,summary='合成材料',
                      updated_at='2026-01-01T00:00:00Z'""", (course,))
        db.execute("UPDATE message SET content='普通介绍'")
        db.execute("UPDATE conversation SET title='栅栏的标题样本' WHERE conversation_id=1")
        db.execute("UPDATE conversation SET summary='仅在摘要出现云杉' WHERE conversation_id=2")
        db.execute("UPDATE message SET content='消息标记在这一轮' WHERE conversation_id=5 AND seq_no=2")
        db.execute("UPDATE conversation SET title='习题课的共同材料' WHERE conversation_id=6")
        db.execute("UPDATE conversation SET title='learn foreign',summary='key points' WHERE conversation_id=7")
        db.execute("UPDATE conversation SET title='栅栏练习 '||conversation_id WHERE conversation_id BETWEEN 8 AND 20")
        for cid, current, status in ((3, "飞雪分类", "CONFIRMED"), (4, "寒树", "PROPOSED")):
            pid = db.execute("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)", (course, current)).lastrowid
            db.execute("INSERT INTO conversation_point(conversation_id,point_id,status) VALUES(?,?,?)", (cid, pid, status))
            if cid == 4:
                db.execute("INSERT INTO knowledge_point_alias(course_id,point_id,alias_name) VALUES(?,?,'桦林备忘')", (course, pid))
    return course
