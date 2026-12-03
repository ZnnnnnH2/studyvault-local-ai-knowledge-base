"""Synthetic identifier review cases with exact offsets in the user's original Chinese text."""
import unittest

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


CASES=(
    ("电话：138 0000 0000","138 0000 0000","手机号"),
    ("电话：+86 138-0000-0000","+86 138-0000-0000","手机号"),
    ("电话：＋８６ １３８－００００－００００","＋８６ １３８－００００－００００","手机号"),
    ("电话：(＋８６) １３８‑００００‑００００","(＋８６) １３８‑００００‑００００","手机号"),
    ("电话：138\u202f0000\u202f0000","138\u202f0000\u202f0000","手机号"),
    ("电话：138****0000","138****0000","手机号"),
    ("电话：0086-13800000000","0086-13800000000","手机号"),
    ("邮箱：lab＠example．org","lab＠example．org","邮箱"),
    ("邮箱：ｃｏｕｒｓｅ＋ｔｅｓｔ＠ｅｘａｍｐｌｅ．ｏｒｇ","ｃｏｕｒｓｅ＋ｔｅｓｔ＠ｅｘａｍｐｌｅ．ｏｒｇ","邮箱"),
    ("Mail o'example@example.org.","o'example@example.org","邮箱"),
    ("学号为：DS-DEMO-26","DS-DEMO-26","学号"),
    ("学号：Ａ２０２６ＤＥＭＯ","Ａ２０２６ＤＥＭＯ","学号"),
    ("student ID 是：course-demo-2026","course-demo-2026","学号"),
    ("学生编号："+("D"*40),"D"*40,"学号"),
    ("学生姓名：阿依·示例","阿依·示例","姓名"),
    ("姓名为张示例同学，已填写。","张示例","姓名"),
    ("我的名字是𠮷示例。","𠮷示例","姓名"),
    ("姓名：欧阳示例，签到。","欧阳示例","姓名"),
    ("证件号：１１００００２００００１０１０００Ｘ","１１００００２００００１０１０００Ｘ","身份证号"),
)
NEUTRAL=("SQL SELECT id FROM sample;","课程编号 20261203","邮件提醒已关闭",
         "学号列存储数值。","更新手机号字段前先做备份。","示例链接 https://example.org/sql",
         "不完整号码 138-12-456。","四位日期 2026-12-03","姓名与人数均为数据库字段。")


class ReviewTextTest(DatabaseTest):
    def setUp(self):
        super().setUp();self.restore();self.client=self.enterContext(TestClient(app.app))

    def review(self,content):
        new=self.client.post("/api/study/materials",json={"title":"隐私验收合成讲义","content":content}).json()
        choice={"kind":"material","id":new["id"],"scope":"whole"}
        checked=self.client.post("/api/study/preview",json={"entries":[choice]})
        self.assertEqual(checked.status_code,200,checked.text)
        return choice,checked.json()

    def test_sensitive_original_offsets_and_nonidentifying_course_text(self):
        for body,value,kind in CASES:
            with self.subTest(body=body):
                original="🧪 课程合成样例\r\n"+body+"\r\n可分享课程结论。"
                choice,data=self.review(original)
                item=data["items"][0]
                self.assertEqual(data["pending"],1)
                self.assertEqual([(h["kind"],h["value"]) for h in item["hits"]],[(kind,value)])
                hit=item["hits"][0]
                self.assertEqual(item["original"][hit["start"]:hit["end"]],value)
                self.assertNotIn(value,item["outgoing"])
                kept=self.client.post("/api/study/preview",json={"entries":[dict(choice,decisions={hit["key"]:"keep"})]}).json()
                self.assertTrue(kept["ready"]);self.assertEqual(kept["items"][0]["outgoing"],original.replace("\r\n","\n"))
        for body in NEUTRAL:
            with self.subTest(body=body):
                _,data=self.review(body)
                self.assertEqual((data["pending"],data["items"][0]["outgoing"]),(0,body))

    def test_fragment_only_intersects_part_of_fullwidth_address(self):
        original="🙂邮箱：ＴＥＳＴ＠ｅｘａｍｐｌｅ．ｏｒｇ。\n仅这一行可以公开。"
        choice,whole=self.review(original)
        hit=whole["items"][0]["hits"][0]
        fragment={"start":hit["start"]+2,"end":hit["end"]-3}
        part=dict(choice,scope="fragments",fragments=[fragment],decisions={hit["key"]:"redact"})
        data=self.client.post("/api/study/preview",json={"entries":[part]}).json()
        self.assertTrue(data["ready"]);self.assertEqual(data["items"][0]["outgoing"],"〔邮箱已隐去〕")
        self.assertNotIn("可以公开",data["items"][0]["outgoing"])


if __name__=="__main__":
    unittest.main()
