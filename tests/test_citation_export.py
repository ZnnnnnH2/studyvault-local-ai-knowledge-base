import base64
import hashlib
import json

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class CitationExportTest(DatabaseTest):
    def setUp(self):
        super().setUp();self.restore();self.client=self.enterContext(TestClient(app.app))
        self.body="私有相邻前文。\r\n🙂 外键可维护参照完整性。`三个符号```。\n私有相邻后文。"
        self.phrase=self.body.splitlines()[1]
        def material(title,content):
            return self.client.post("/api/study/materials",json={"title":title,"content":content}).json()
        a=material("甲讲义 · 私有名字",self.body)
        b=material("另一本资料的私有题名","外键也能引用另一张表。乙库哨兵。")
        self.question="外键如何理解？私人问题备注。"
        self.turn=self.client.post("/api/study/ask",json={"question":self.question,"sources":[a,b]}).json()
        self.index=next(i for i,c in enumerate(self.turn["citations"]) if c["quote"]==self.phrase)
        self.assertTrue(any(c["id"]==b["id"] for c in self.turn["citations"]))
        self.mid=a["id"]
        self.path=f"/api/study/turns/{self.turn['turn_id']}/citation-export"

    def export(self,**options):
        return self.client.post(self.path,json={"turn_key":self.turn["turn_key"],"indices":[self.index],**options})

    def test_selective_markdown_keeps_raw_characters_and_opt_in_context(self):
        response=self.export()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        text=response.json()["content"]
        self.assertIn(self.phrase,text);self.assertIn("````text\n"+self.phrase+"\n````",text)
        self.assertIn("甲讲义",text);self.assertIn("当前资料第 2 行",text)
        for hidden in ("乙库哨兵","另一本资料","私有相邻前文","私有相邻后文","私人问题备注"):
            self.assertNotIn(hidden,text)
        opt=self.export(context=True,question=True,titles=False).json()["content"]
        for shown in ("私有相邻前文","私有相邻后文",self.question):
            self.assertIn(shown,opt)
        self.assertNotIn("私有名字",opt)
        self.assertEqual(self.export(indices=[]).status_code,422)
        self.assertEqual(self.export(indices=[False]).status_code,422)
        self.assertEqual(self.export(indices=[99999]).status_code,422)
        self.assertEqual(self.export(turn_key="f"*64).status_code,409)

    def test_jsonld_selectors_name_exact_old_utf8_text_version(self):
        exported=self.export(format="jsonld",titles=False).json()
        doc=json.loads(exported["content"]);entry=doc["first"]["items"][0]
        self.assertEqual((doc["type"],doc["total"],doc["first"]["type"]),("AnnotationCollection",1,"AnnotationPage"))
        self.assertEqual(doc["first"]["partOf"],doc["id"])
        selector,pos=entry["target"]["selector"]
        self.assertEqual(selector,{"type":"TextQuoteSelector","exact":self.phrase})
        self.assertEqual(self.body[pos["start"]:pos["end"]],self.phrase)
        self.assertEqual(entry["target"]["source"],"ni:///sha-256;"+base64.urlsafe_b64encode(hashlib.sha256(self.body.encode()).digest()).rstrip(b"=").decode())
        for hidden in ("source_key",self.turn["turn_key"],"私有名字","私有相邻","私人问题备注","乙库哨兵"):
            self.assertNotIn(hidden,exported["content"])
        self.assertIn("format",entry["body"])

    def test_deleted_or_unverified_source_still_exports_only_saved_evidence(self):
        self.client.delete(f"/api/study/materials/{self.mid}").raise_for_status()
        self.client.post("/api/study/materials",json={"title":"取代资料","content":"只在新库里出现的内容。"}).raise_for_status()
        text=self.export().json()["content"]
        self.assertIn("原资料已移除",text);self.assertIn(self.phrase,text);self.assertNotIn("只在新库",text)
        with app.connect() as db:
            raw=db.execute("SELECT response_json FROM qa_turn WHERE turn_id=?",(self.turn["turn_id"],)).fetchone()[0]
            result=json.loads(raw)
            for c in result["citations"]:
                for field in ("selectors","source_key","source_fingerprint"): c.pop(field,None)
            db.execute("UPDATE qa_turn SET response_json=? WHERE turn_id=?",(json.dumps(result),self.turn["turn_id"]))
        self.turn=self.client.get(f"/api/study/turns/{self.turn['turn_id']}").json()
        legacy=json.loads(self.export(format="jsonld",context=True).json()["content"])["first"]["items"][0]
        self.assertIn("原来源身份需人工核对",legacy["body"]["value"])
        self.assertEqual(legacy["target"]["selector"],[{"type":"TextQuoteSelector","exact":self.phrase}])
        self.assertTrue(legacy["target"]["source"].endswith(":snapshot"))
