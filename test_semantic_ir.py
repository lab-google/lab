import sqlite3,unittest,json
import z3
from core.db import SCHEMA,source,document,section
from core.semantic_queue import DDL,store
from core.semantic_ir import sync,compile_ir,KIND
from core.catalog_versions import update

class SemanticIR(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(":memory:");self.c.executescript(SCHEMA+DDL)
        source(self.c,"public:fixture","https://example.org","bank")
        self.doc,_=document(self.c,"public:fixture","a",{"v":1},"0"*64)
        self.text="申請人不得轉讓點數。符合資格者。經書面同意者除外。"
        self.sec=section(self.c,self.doc,"body",self.text)
        self.obj={"quote":"申請人不得轉讓點數。","subject":"申請人","effect":"deny","variable":"transfer",
          "comparison":None,"value":None,"unit":None,"conditions":["符合資格者"],"exceptions":["經書面同意者除外"]}
        store(self.c,self.sec,self.doc,"body",self.text,self.obj,"fixture")
    def tearDown(self):self.c.close()
    def test_saved_guards_and_replay(self):
        rows,r=sync(self.c);self.assertEqual(r["new_predicates"],1)
        rid,ir,_=rows[0];self.assertEqual(ir["exceptions"][0]["text"],"經書面同意者除外")
        rule,active,pred=compile_ir(ir,"t");s=z3.Solver();s.add(rule,active,z3.Not(pred))
        self.assertEqual(s.check(),z3.unsat)
        s=z3.Solver();s.add(rule,z3.Bool("t_scope"),z3.Bool("t_condition_0"),
            z3.Bool("t_exception_0"),z3.Not(pred))
        self.assertEqual(s.check(),z3.sat)
        self.assertEqual(sync(self.c)[1]["new_predicates"],0)
        self.assertEqual(self.c.execute("SELECT status FROM rules WHERE id=?",(rid,)).fetchone()[0],"UNKNOWN")
    def test_outage_not_repeal_and_revision(self):
        sync(self.c);source(self.c,"public:fixture","https://example.org","bank","FAILED")
        self.assertEqual(sync(self.c)[1]["stored_predicates"],0)
        self.assertIsNone(self.c.execute("SELECT system_to FROM rules WHERE kind=?",(KIND,)).fetchone()[0])
        source(self.c,"public:fixture","https://example.org","bank")
        document(self.c,"public:fixture","a",{"v":2},"1"*64);sync(self.c)
        self.assertIsNotNone(self.c.execute("SELECT system_to FROM rules WHERE kind=?",(KIND,)).fetchone()[0])
    def test_catalog_versions(self):
        def row(i,title,contact="private"):return {"資料集識別碼":i,"資料集名稱":title,"提供機關聯絡人姓名":contact}
        a=update(self.c,[row("1","one"),row("2","two")],"a")
        self.assertEqual(a["changes"]["new_or_returned"],2)
        b=update(self.c,[row("1","one","other"),row("3","three")],"b")
        self.assertEqual(b["changes"],{"unchanged":1,"new_or_returned":1,"not_seen":1})
        c=update(self.c,[row("1","changed"),row("3","three")],"c")
        self.assertEqual(c["changes"]["changed"],1)
        self.assertNotIn("private",str(self.c.execute("SELECT fields FROM catalog_dataset_versions").fetchall()))
    def test_catalog_duplicate_rows_and_failure(self):
        row={"資料集識別碼":"1","資料集名稱":"A"}
        self.assertEqual(update(self.c,[row,row],"a")["datasets"],1)
        with self.assertRaises(ValueError):update(self.c,[{}],"b")
        self.assertEqual(self.c.execute("SELECT count(*) FROM catalog_dataset_versions WHERE system_to IS NULL").fetchone()[0],1)
