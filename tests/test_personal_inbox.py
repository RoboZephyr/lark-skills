import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "skills/lark-personal-inbox/inbox.py"
spec = importlib.util.spec_from_file_location("inbox", script)
inbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inbox)


class InboxFlow(unittest.TestCase):
    def test_private_confirmation_and_repeated_source(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE drafts(id TEXT PRIMARY KEY, title TEXT, link TEXT)")
        event = dict(sender_id="owner", message_id="msg1", chat_type="group",
                     message_type="text", content="记待办", reply_to="source")
        rows = {}

        def table(verb, *args):
            if verb == "+record-list":
                field, _, value = json.loads(args[1])["conditions"][0]
                ids = [key for key, row in rows.items() if row[field] == value]
                return dict(record_id_list=ids, data=[[rows[key]["标题"]] for key in ids], has_more=False)
            fields = json.loads(args[-1])
            if "--record-id" in args:
                rows[args[1]].update(fields)
            else:
                self.assertFalse(rows)
                rows["rec1"] = fields
            return {"record": {"record_id_list": ["rec1"]}}

        message = dict(message_id="source", msg_type="text", content="核对说明 https://example.org/r/1")
        with patch.dict(os.environ, INBOX_OWNER="owner"), patch.object(inbox, "table", table), patch.object(inbox, "call", return_value={"messages": [message]}):
            self.assertIsNone(inbox.handle(dict(event, sender_id="other"), db))
            preview = inbox.handle(event, db)
            confirm = preview.split("私聊回复：")[1]
            self.assertFalse(rows)
            self.assertIsNone(inbox.handle(dict(event, content=confirm), db))
            def private(text):
                return inbox.handle(dict(event, chat_type="p2p", content=text), db)
            self.assertIn("已记录", private(confirm))
            self.assertIn("已有记录", private(confirm))
            self.assertIn("核对说明", private("我的待办"))
            private("完成 rec1")
            self.assertIn("没有待处理", private("我的待办"))
            self.assertIn("已有记录", private(confirm))

    def test_execute_only_for_owner_in_private_and_once_per_event(self):
        import tempfile
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE runs(message_id TEXT PRIMARY KEY, result TEXT)")
        event = dict(sender_id="owner", message_id="m2", chat_type="p2p",
                     message_type="text", content="执行 rec1 列出三个步骤")

        def runner(args, **kwargs):
            self.assertIn("三个步骤", kwargs["input"])
            self.assertIn("read-only", args)
            Path(args[args.index("--output-last-message") + 1]).write_text("步骤一")

        item = {"fields": ["标题", "状态"], "data": [["整理步骤", "待处理"]]}
        with tempfile.TemporaryDirectory() as workspace, patch.dict(os.environ, INBOX_OWNER="owner", INBOX_CODEX_WORKDIR=workspace), patch.object(inbox, "table", return_value=item), patch.object(inbox.subprocess, "run", side_effect=runner) as run:
            self.assertIsNone(inbox.handle(dict(event, sender_id="other"), db))
            self.assertIsNone(inbox.handle(dict(event, chat_type="group"), db))
            self.assertIn("步骤一", inbox.handle(event, db))
            self.assertIn("步骤一", inbox.handle(event, db))
            self.assertEqual(run.call_count, 1)
            direct = dict(event, message_id="m3", content="列出三个步骤")
            with patch.object(inbox, "table", side_effect=AssertionError("unexpected table access")):
                self.assertIn("步骤一", inbox.handle(direct, db))
                self.assertIn("步骤一", inbox.handle(direct, db))
                with patch.dict(os.environ, INBOX_BOT_ID="bot"):
                    group = dict(direct, message_id="m4", chat_type="group", content="@助手 列出三个步骤")
                    self.assertIsNone(inbox.handle(dict(group, mentions=[{"id":"other"}]), db))
                    self.assertIn("步骤一", inbox.handle(dict(group, mentions=[{"id":"bot","name":"助手"}]), db))
            self.assertEqual(run.call_count, 3)
