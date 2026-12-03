from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

import app
from test_workflows import DatabaseTest


class MaterialEditingTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.restore()
        self.client=self.enterContext(TestClient(app.app))

    def test_creation_retry_preserves_source_layout_and_never_resurrects_a_deleted_result(self):
        path="/api/study/materials"
        body={"title":"代码讲义","content":"    SELECT 1;\r\n🙂公开记录。\r\n","request_id":"a"*32}
        with ThreadPoolExecutor(2) as pool:
            calls=list(pool.map(lambda _:self.client.post(path,json=body), range(2)))
        self.assertTrue(all(c.status_code==200 for c in calls))
        first,second=[c.json()["id"] for c in calls]
        self.assertEqual(first,second)
        stored=self.client.get(f"/api/study/source/material/{first}").json()
        self.assertEqual(stored["content"],body["content"])
        self.assertEqual(self.client.post(path,json={**body,"content":"其他资料"}).status_code,409)
        self.client.delete(f"{path}/{first}",params={"source_key":stored["source_key"],"version":stored["edit_version"]}).raise_for_status()
        self.assertEqual(self.client.post(path,json=body).status_code,410)
        self.assertEqual(self.client.get("/api/study/sources",params={"kind":"material"}).json()["total"],0)

    def test_two_writes_from_the_same_version_never_lose_a_revision(self):
        created=self.client.post("/api/study/materials",json={"title":"外键讲义","content":"旧记录。"}).json()
        mid=created["id"];url=f"/api/study/materials/{mid}"
        base=self.client.get(f"/api/study/source/material/{mid}").json()
        editors=[{"title":"外键讲义","content":f"来自窗口 {i} 的说明。","source_key":base["source_key"],"version":base["edit_version"]}
                 for i in range(2)]
        with ThreadPoolExecutor(2) as pool:
            result=list(pool.map(lambda value:self.client.patch(url,json=value),editors))
        self.assertEqual(sorted(r.status_code for r in result),[200,409])
        winner=next(i for i,reply in enumerate(result) if reply.status_code==200)
        self.assertEqual(self.client.patch(url,json=editors[winner]).json()["edit_version"],result[winner].json()["edit_version"])
        self.assertEqual(self.client.delete(url,params={"source_key":base["source_key"],"version":base["edit_version"]}).status_code,409)
        current=result[winner].json()
        self.client.delete(url,params={"source_key":current["source_key"],"version":current["edit_version"]}).raise_for_status()
        identical=self.client.post("/api/study/materials",json={"title":base["title"],"content":base["content"]}).json()
        self.assertEqual(identical["id"],mid)
        self.assertEqual(self.client.patch(url,json=editors[winner]).status_code,410)
        self.assertEqual(self.client.delete(url,params={"source_key":base["source_key"],"version":base["edit_version"]}).status_code,410)

    def test_edit_only_owns_personal_record(self):
        mid=self.client.post("/api/study/materials",json={"title":"个人笔记","content":"个人内容"}).json()["id"]
        row=self.client.get(f"/api/study/source/material/{mid}").json()
        with app.connect() as db:
            db.execute("INSERT INTO app_user(user_id,role_id,username,display_name) VALUES(2,1,'student2','学生乙')")
            db.execute("UPDATE study_material SET owner_id=2 WHERE material_id=?",(mid,))
        payload={"title":"新标题","content":"新正文","source_key":row["source_key"],"version":row["edit_version"]}
        self.assertEqual(self.client.patch(f"/api/study/materials/{mid}",json=payload).status_code,404)
