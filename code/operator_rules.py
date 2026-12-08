"""Propose and confirm operator-owned screening rules."""
from __future__ import annotations

import json
import re
import sqlite3

from telegram_store import strip_credentials


RULE_REQUEST = re.compile(
    r"^(?:请\s*)?(?:更新(?:筛选)?规则|修改(?:筛选)?规则|设置(?:筛选)?规则|新规则)"
    r"\s*[：:]\s*(?P<rule>.+)$"
    r"|^(?:请\s*)?(?:以后|今后|接下来)(?:帮我|请|就)?(?:只看|只筛选|重点找|帮我找|只找)"
    r"\s*(?P<plain>.+)$"
)
RULE_DECISION = re.compile(r"^(?P<action>确认|取消)(?:筛选)?规则\s*(?P<revision>[1-9][0-9]{0,8})?[。！!]?$")


def parse_rule(text):
    decision = RULE_DECISION.fullmatch(text)
    if decision is not None:
        action = "rule_confirm" if decision["action"] == "确认" else "rule_cancel"
        return action, decision["revision"] or ""
    request = RULE_REQUEST.fullmatch(text)
    if request is not None:
        rule = request["rule"] or request["plain"]
        if rule.strip(" 。！!"):
            return "rule_propose", rule.strip(" 。！!")
    return None


class RuleBook:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS screening_rules(
            revision INTEGER PRIMARY KEY AUTOINCREMENT, rule TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('draft','active','cancelled','superseded'))
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS screening_rule_actions(
            request_key TEXT PRIMARY KEY, response TEXT NOT NULL
        )""")
        db.commit()

    def active(self):
        row = self.db.execute("SELECT revision,rule FROM screening_rules WHERE status='active'").fetchone()
        return (int(row[0]), str(row[1])) if row else (0, "")

    def apply(self, action, argument, request_key):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.db.execute(
                "SELECT response FROM screening_rule_actions WHERE request_key=?", (request_key,)
            ).fetchone()
            if previous is not None:
                return str(previous[0])
            response = self._update(action, argument)
            self.db.execute(
                "INSERT INTO screening_rule_actions(request_key,response) VALUES(?,?)", (request_key, response)
            )
            return response

    def _update(self, action, argument):
        if action == "rule_propose":
            rule = strip_credentials(argument).strip()
            if not rule or rule != argument:
                return "请用不含凭据的文字重新描述筛选规则。"
            self.db.execute("UPDATE screening_rules SET status='superseded' WHERE status='draft'")
            revision = self.db.execute(
                "INSERT INTO screening_rules(rule,status) VALUES(?,'draft')", (rule,)
            ).lastrowid
            return (
                f"规则 {revision} 草案：筛选时按「{rule}」判断。\n"
                f"命中示例：发言人明确表达自己符合「{rule}」的需求或合作意向，并给出具体条件。\n"
                "排除示例：只转发他人的消息、只提产品名或仅闲聊，原文没有支持该条件。\n"
                f"回复「确认规则 {revision}」生效，或「取消规则 {revision}」。"
            )
        if action not in ("rule_confirm", "rule_cancel"):
            raise ValueError("unexpected rule action")
        if not argument.isascii() or not argument.isdigit():
            return "请回复带编号的指令，例如「确认规则 2」或「取消规则 2」。"
        revision = int(argument)
        draft = self.db.execute(
            "SELECT rule FROM screening_rules WHERE revision=? AND status='draft'", (revision,)
        ).fetchone()
        if draft is None:
            return f"规则 {revision} 没有可处理的草案。"
        if action == "rule_cancel":
            self.db.execute("UPDATE screening_rules SET status='cancelled' WHERE revision=?", (revision,))
            return f"已取消规则 {revision} 草案。"
        self.db.execute("UPDATE screening_rules SET status='superseded' WHERE status='active'")
        self.db.execute("UPDATE screening_rules SET status='active' WHERE revision=?", (revision,))
        return f"规则 {revision} 已生效。尚未完成初筛或复核的消息会按此规则处理。"


def model_profile(base, revision, rule):
    if not revision:
        return base
    return json.dumps({"operator_rule_revision": revision, "operator_confirmed_criteria": rule}, ensure_ascii=False)
