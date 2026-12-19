"""Offline retrieval for the explicitly enabled CareStar demo profile."""
from datetime import date, timedelta
from pathlib import Path
import re
import sys
import time

DEMO_DIR = Path(__file__).resolve().parent / "run" / "luna-demo-v1"


def open_graph(directory):
    # Reuse the installed GuardianStar modules without starting board_main.
    hardware_path = Path("/root/guardianstar-merged/hardware/guardian/memory.py")
    try:
        hardware_available = hardware_path.is_file()
    except OSError:
        hardware_available = False
    if hardware_available:
        sys.path.append("/root/guardianstar-merged")
    from hardware.guardian.memory import Graph
    from hardware.guardian.storage import Store
    return Graph(directory, Store(directory / "local-only.sqlite3"))


class Companion:
    def __init__(self, directory=DEMO_DIR):
        self.directory = directory
        self.graph = None
        self.previous = None
        self.until = 0

    def answer(self, said, today=None):
        marker = self.directory / "enabled"
        if not marker.is_file():
            return None
        text = re.sub(r"[\s，。！？、,.!?]", "", said)
        if not text:
            return None
        today = today or date.today()
        last = self.previous if time.monotonic() < self.until else None
        topic = None
        if re.search(r"(摔|跌|撞).*(头|脖子|髋部|后背)|站不起来|起不来了", text):
            return "请马上呼叫急救，让身边的人来帮忙，不要勉强起身。"
        if re.search(r"去(哪[里儿]?|什么地方)|上哪|往哪|去哪玩|出门好|能出门|适合出门|出去走走|今天.*(安排|干什么|做什么|去哪|去哪儿|出不出去)|建议.*出门", text):
            topic = "outing"
        elif re.search(r"^(请|麻烦|帮我)?(带我去|导航|我要去|我想去|去|前往)", text):
            self.previous = None
            return None
        elif re.search(r"摔|跌倒|昨天.*(怎么|发生|什么事)|为何.*休息|为什么.*休息", text):
            topic = "fall"
        elif re.search(r"茶缸|珠子|算盘珠|趣事|有趣|好玩|讲个故事", text):
            topic = "story"
        elif "算盘" in text:
            topic = "abacus"
        elif re.search(r"信用社|信用舍|上班|工作|单位|年轻|干什么的|以前.*做什么|过去的事|聊聊过去|往事|从前", text):
            topic = "work"
        elif re.search(r"老伴|周建国|爱人", text):
            topic = "family"
        elif re.search(r"针线|缝纫|爱好|喜欢做", text):
            topic = "hobby"
        elif re.search(r"海边|散步", text):
            topic = "walk"
        elif re.search(r"我是谁|我叫什么|多大(了|岁)|几岁|认识我|记得我吗", text):
            topic = "profile"
        elif re.search(r"住在哪|住哪|我家在哪", text):
            topic = "home"
        elif last and re.search(r"然后呢|后来呢|接着|继续|再讲|再说|还记得吗|还有呢|不记得|忘了|为什么|怎么回事|说说看|好啊", text):
            topic = {"work":"story", "story":"abacus", "abacus":"youth", "family":"walk",
                     "outing":"fall", "fall":"hobby", "profile":"work", "hobby":"family"}.get(last, "work")
        elif re.search(r"聊聊|陪我|说说话|寂寞", text):
            topic = "hobby"
        if not topic:
            return None
        if self.graph is None:
            self.graph = open_graph(self.directory)
        rows = self.graph.recall(marker.read_text(encoding="utf8").strip())
        facts = {n["attributes"]["topic"]: n["attributes"] for n in rows}
        self.previous, self.until = topic, time.monotonic() + 180
        if topic in ("fall", "outing"):
            event = facts.get("fall")
            yesterday = today - timedelta(days=1)
            if event and event.get("date") == yesterday.isoformat():
                return "您昨天不小心摔了一跤。今天先在家休息吧。要是还疼或不舒服，请尽快就医。"
            if topic == "outing":
                return "今天想在家做点针线活，还是和老伴一起散散步？"
            if event and "昨天" not in text and event["date"] <= today.isoformat():
                day = date.fromisoformat(event["date"])
                return f"记录里，您在{day.month}月{day.day}日摔了一跤。您现在感觉怎么样？"
            return "这一天我没有找到相关记录。您愿意跟我说说吗？"
        fact = facts.get(topic)
        if not fact:
            return "这件事我还不知道，您愿意讲给我听吗？"
        return fact["summary"] + fact.get("follow", "")


companion = Companion()
