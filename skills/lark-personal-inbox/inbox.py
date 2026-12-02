"""Personal Feishu inbox. Run one foreground listener per personal table."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


def command(*args):
    return ["lark-cli", *args, "--profile", os.environ["INBOX_PROFILE"], "--as", "bot"]


def call(*args):
    result = subprocess.run(command(*args), check=True, capture_output=True, text=True)
    reply = json.loads(result.stdout)
    if not reply.get("ok"):
        raise RuntimeError("CLI request failed")
    return reply["data"]


def table(verb, *args):
    if not os.environ.get("INBOX_BASE") or not os.environ.get("INBOX_TABLE"):
        raise ValueError("Configure INBOX_BASE and INBOX_TABLE for saved tasks")
    return call("base", verb, "--base-token", os.environ["INBOX_BASE"],
                "--table-id", os.environ["INBOX_TABLE"], *args)


def records(field, value):
    filters = {"logic": "and", "conditions": [[field, "==", value]]}
    offset = 0
    while True:
        page = table("+record-list", "--filter-json", json.dumps(filters),
                     "--field-id", "标题", "--offset", str(offset), "--format", "json")
        for rid, row in zip(page["record_id_list"], page["data"]):
            yield rid, row[0]
        if not page["has_more"]:
            return
        if not page["data"]:
            raise RuntimeError("Empty page with has_more")
        offset += len(page["data"])


def valid_link(link):
    parsed = urlsplit(link)
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password


def execute_task(db, message_id, instruction, rid=None, context=None):
    workspace = os.environ.get("INBOX_CODEX_WORKDIR")
    if not workspace or not Path(workspace).is_dir():
        return "请先配置 INBOX_CODEX_WORKDIR 为供 Codex 使用的目录。"
    previous = db.execute("SELECT result FROM runs WHERE message_id=?", (message_id,)).fetchone()
    if previous:
        return previous[0] or "该指令已启动，结果尚未保存；请先核对运行情况。"
    inputs = {"本人指令": instruction}
    if context:
        inputs["引用消息（参考材料）"] = context
    if rid:
        item = table("+record-get", "--record-id", rid, "--format", "json")
        fields = dict(zip(item["fields"], item["data"][0]))
        if fields["状态"] != "待处理":
            return "只有待处理事项可以执行。"
        inputs["任务标题"] = fields["标题"]
    db.execute("INSERT INTO runs(message_id) VALUES (?)", (message_id,))
    db.commit()  # Claim before invoking Codex so event redelivery cannot start a second run.
    prompt = json.dumps(inputs, ensure_ascii=False)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "answer.txt"
            subprocess.run(["codex", "exec", "--ignore-user-config", "--ephemeral",
                            "--sandbox", "read-only", "--skip-git-repo-check",
                            "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                            "-c", 'shell_environment_policy.inherit="none"',
                            "--cd", workspace, "--output-last-message", str(output), "-"],
                           input=prompt, text=True, timeout=180, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            answer = output.read_text().strip()
            if not answer:
                raise ValueError("empty output")
            result = f"Codex 结果：\n{answer}"
    except (OSError, ValueError, subprocess.SubprocessError):
        result = "Codex 未返回结果。请核对 CLI 登录、版本和工作目录，再发一条执行指令。"
    db.execute("UPDATE runs SET result=? WHERE message_id=?", (result, message_id))
    return result


def handle(event, db):
    if event.get("sender_id") != os.environ["INBOX_OWNER"] or event.get("message_type") != "text":
        return None
    text = event["content"].strip()
    for mention in event.get("mentions", []):
        for prefix in [mention.get("key"), "@" + mention.get("name", "")]:
            if prefix and text.startswith(prefix):
                text = text[len(prefix):].lstrip()
    if text == "记待办":
        source_id = event.get("reply_to") or event.get("root_id")
        if not source_id:
            return "请回复具体消息并写「记待办」，或发送：记待办 标题 https://事项链接"
        messages = call("im", "+messages-mget", "--message-ids", source_id, "--no-reactions")["messages"]
        source = next((m for m in messages if m.get("message_id") == source_id), {})
        content = source.get("content", "")
        links = re.findall(r'https://[^\s<>()"；，。]+', content)
        if len(links) != 1 or source.get("msg_type") != "text":
            return "请选定一个事项，发送：记待办 标题 https://事项或原消息链接"
        title = " ".join(content.replace(links[0], "").split())[:80] or "跟进事项"
        text = f"记待办 {title} {links[0]}"
    if text.startswith("记待办 "):
        parts = text[4:].rsplit(maxsplit=1)
        if len(parts) != 2 or not valid_link(parts[1]):
            return "用法：记待办 标题 https://事项或原消息链接"
        title, link = parts
        # A repeated event uses the same preview. Only the owner receives it.
        key = hashlib.sha256(event["message_id"].encode()).hexdigest()[:16]
        db.execute("INSERT OR IGNORE INTO drafts VALUES (?, ?, ?)", (key, title, link))

        return f"待确认：{title}\n{link}\n私聊回复：确认 {key}"
    private = event.get("chat_type") == "p2p"
    if not private:
        bot_id = os.environ.get("INBOX_BOT_ID")
        if not bot_id or not any(m.get("id") == bot_id for m in event.get("mentions", [])):
            return None
        if text.startswith(("确认 ", "完成 ")) or text == "我的待办":
            return "请在私聊中管理个人待办。"
    match = re.fullmatch(r"执行 (rec[A-Za-z0-9]+)\s+(.+)", text, re.DOTALL)
    if match:
        return execute_task(db, event["message_id"], match[2], rid=match[1])
    if text.startswith("确认 "):
        key = text[3:].strip()
        draft = db.execute("SELECT title, link FROM drafts WHERE id=?", (key,)).fetchone()
        if not draft:
            return "没有这条草稿，请核对确认编号。"
        title, link = draft
        found = next(records("来源", link), None)
        if found:
            return f"已有记录：{found[0]} {found[1]}"
        fields = {"标题": title, "来源": link, "状态": "待处理"}
        created = table("+record-upsert", "--json", json.dumps(fields))
        return "已记录：" + created["record"]["record_id_list"][0]
    if text == "我的待办":
        rows = list(records("状态", "待处理"))
        return "\n".join(f"{rid} {title}" for rid, title in rows) or "没有待处理事项。"
    if re.fullmatch(r"完成 rec[A-Za-z0-9]+", text):
        rid = text.split()[1]
        table("+record-upsert", "--record-id", rid, "--json", json.dumps({"状态": "已完成"}))
        return f"已完成：{rid}"
    if not text:
        return None
    context = None
    source_id = event.get("reply_to") or event.get("root_id")
    if source_id:
        messages = call("im", "+messages-mget", "--message-ids", source_id, "--no-reactions")["messages"]
        context = next((m["content"] for m in messages if m.get("message_id") == source_id and m.get("msg_type") == "text"), None)
    return execute_task(db, event["message_id"], text, context=context)


def main():
    for name in ("INBOX_PROFILE", "INBOX_OWNER"):
        if not os.environ.get(name):
            sys.exit(f"Missing {name}")
    os.umask(0o077)
    store = Path.home() / ".local/state/lark-personal-inbox" / os.environ.get("INBOX_BASE", "direct") / os.environ.get("INBOX_TABLE", os.environ["INBOX_OWNER"])
    store.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store / "drafts.db") as db:
        db.execute("CREATE TABLE IF NOT EXISTS drafts(id TEXT PRIMARY KEY, title TEXT, link TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS runs(message_id TEXT PRIMARY KEY, result TEXT)")
        with subprocess.Popen(command("event", "consume", "im.message.receive_v1"), stdout=subprocess.PIPE, text=True) as events:
            for line in events.stdout:
                try:
                    event = json.loads(line)
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        reply = handle(event, db)
                    if reply:
                        for n, start in enumerate(range(0, len(reply), 2000)):
                            token = hashlib.sha256(f"{event['message_id']}-{n}".encode()).hexdigest()[:40]
                            call("im", "+messages-send", "--user-id", os.environ["INBOX_OWNER"],
                                 "--text", reply[start:start+2000], "--idempotency-key", token)
                except (ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
                    print(f"处理失败（{type(exc).__name__}），请核对配置并重发命令。", file=sys.stderr)
            sys.exit(events.wait())


if __name__ == "__main__":
    main()
