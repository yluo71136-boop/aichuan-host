"""No network or third-party packages required. All data is temporary."""
import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from host import Store, Refuse, offline


def uid():
    return str(uuid4())


def message(state, text):
    return dict(thread=state["thread"], revision=state["revision"], text=text, id=uid())


class TestHost(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.host=Store(self.folder)
        self.before=self.host.handle('/state',{})

    def send(self,p):
        return self.host.handle('/send',p)

    def test_receipt_by_thread(self):
        self.assertIsNone(self.before["last_id"])
        first=message(self.before,"same")
        a=self.send(first)
        self.assertEqual(a["last_id"],first["id"])
        second=message(a,"same")
        b=self.send(second)
        self.assertEqual(self.send(first)["last_id"],second["id"])
        self.assertIsNone(self.host.handle("/new",{"id":uid()})["last_id"])
        self.assertEqual(b["last_id"],self.host.handle("/select",{"thread":a["thread"]})["last_id"])

    def test_private_ref_not_in_response(self):
        observed=[]
        def callback(turn):
            observed.append(turn)
            return "internal-ref", "OK"
        self.host=Store(self.folder,turn_handler=callback)
        p=message(self.before,"first")
        one=self.send(p)
        two=self.send(message(one,"second"))
        self.assertEqual(observed[0].request,p["id"])
        self.assertEqual(observed[1].thread,one["thread"])
        self.assertEqual(observed[1].history,(("first","OK"),))
        self.assertEqual(observed[1].prior_ref,"internal-ref")
        self.assertNotIn("internal-ref",str(two))

    def test_switch_during_delivery(self):
        def switch(turn):
            self.host.handle("/new",{"id":uid()})
            return None, "finished"
        self.host=Store(self.folder,turn_handler=switch)
        p=message(self.before,"first")
        with self.assertRaises(Refuse) as err:
            self.send(p)
        self.assertEqual(err.exception.code,409)
        self.assertEqual(self.host.handle("/state",{})["messages"],[])
        original=self.host.handle("/select",{"thread":p["thread"]})
        self.assertEqual(original["last_id"],p["id"])
        self.assertEqual(original["messages"][-1]["content"],"finished")

    def test_reopen(self):
        word=uid()
        one=self.send(message(self.before,"记住暗号："+word))
        self.host=Store(self.folder)
        self.assertEqual(one,self.host.handle("/state",{}))
        two=self.send(message(one,"刚才的暗号是什么？"))
        self.assertIn(word,two["messages"][-1]["content"])
        self.assertEqual(two["revision"],2)

    def test_split(self):
        first=self.send(message(self.before,"记住暗号：樱桃"))
        second=self.host.handle("/new",{"id":uid()})
        unseen=self.send(message(second,"刚才的暗号是什么？"))
        self.assertNotIn("樱桃",str(unseen["messages"]))
        self.assertEqual(first["messages"],self.host.handle("/select",dict(thread=first["thread"]))["messages"])

    def test_old_tab(self):
        self.host.handle("/new",{"id":uid()})
        with self.assertRaises(Refuse):
            self.send(message(self.before,"hello"))

    def test_stale_revision(self):
        self.send(message(self.before,"hi"))
        with self.assertRaises(Refuse):
            self.send(message(self.before,"hi again"))

    def test_same_id_after_restart(self):
        p=message(self.before,"hello")
        first=self.send(p)
        self.host=Store(self.folder)
        self.assertEqual(first,self.send(p))
        with self.assertRaises(Refuse):
            self.send(dict(p,text="different"))

    def test_same_attempt_in_parallel(self):
        calls=[]
        def generated(*args):
            calls.append(1)
            return offline(*args)
        self.host=Store(self.folder,reply=generated)
        p=message(self.before,"abc")
        def submit(_):
            try:
                return self.send(p)["revision"]
            except Refuse as exc:
                return exc.code
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            result=list(pool.map(submit,range(4)))
        self.assertEqual(calls,[1])
        self.assertIn(1,result)
        self.assertTrue(set(result)<={1,409})

    def test_no_retry_on_unknown(self):
        def interrupt(*_):
            raise TimeoutError()
        self.host=Store(self.folder,reply=interrupt)
        p=message(self.before,"message")
        with self.assertRaises(TimeoutError):
            self.send(p)
        self.host=Store(self.folder)
        with self.assertRaises(Refuse):
            self.send(p)
        self.assertTrue(self.host.handle("/state",{})["pending"])
        self.assertFalse(self.host.handle("/new",dict(id=uid()))["pending"])

    def test_no_overrides(self):
        p=message(self.before,"hello")
        for x in (dict(token="unused"),dict(model="other"),dict(role="system"),
                  dict(revision=False),dict(thread="bad"),dict(text="太"*801),dict(text=" \t")):
            with self.assertRaises(Refuse):
                self.send(dict(p,**x))
        self.assertEqual(self.before,self.host.handle("/state",{}))

    def test_unknown_endpoint(self):
        for path in ("/api","/responses","/login","/memory","/tools","/files"):
            with self.assertRaises(Refuse):
                self.host.handle(path,{})


if __name__=="__main__":
    unittest.main()
