"""SC-01 controller: deterministic rules with optional provider-neutral AI."""
import time

import re

SOURCE = "合成示範資料，尚未以真實班級資料校準"
ROLES = [
    ("點子多", "知道基本節水做法", "興奮時容易接話", "同伴正在發言", "保留補充時段"),
    ("帶動討論", "知道活動主題", "等待時容易轉移話題", "起始任務不明", "給予明確第一步"),
    ("仔細觀察", "能提出不同理由", "需要時間整理想法", "發言被打斷", "保留發言或書面選項"),
    ("擅長記錄", "能迅速列出做法", "可能替全組作決定", "時間不足", "邀請同伴參與"),
    ("做事仔細", "能理解簡單任務", "會確認產出與順序", "複合指令不明", "用例子澄清第一步"),
    ("檢查可行性", "能提出生活例子", "少主動爭取發言", "組內已快速決定", "提供具體貢獻方式"),
]
DOMAINS = {
    "R-A": ("清楚且可執行的引導", "說明每組要交什麼，以及現在先做哪一步。", ("first", "output")),
    "R-B": ("尊重且適切的事件回應", "先確認學生需求，再說明課堂可接受的安排。", ("request", "followup")),
    "R-C": ("參與機會與個別支持", "保留原發言者的時段，並提供書面補充選項。", ("floor", "option")),
    "R-D": ("後續檢核與彈性修復", "請學生用自己的話說出下一步，依回答補充說明。", ("check",)),
}
SCENARIO = {
    "id": "SC-01", "version": "1", "rulesVersion": "demo-1", "rubricVersion": "1",
    "generation": "deterministic-demo-1", "seed": 1, "source": SOURCE,
    "title": "從全班聆聽到小組合作",
    "brief": "每組提出兩項校園節水做法與理由，最後分享一項。請自行說明任務、安排合作並回應學生。",
    "roles": {f"S{i:02}": dict(zip(("strength", "knowledge", "tendency", "trigger", "support"), row),
                               group="甲組" if i <= 3 else "乙組") for i, row in enumerate(ROLES, 1)},
    "rubric": list(DOMAINS),
}
# Event window uses the number of previously committed turns.
EVENTS = [
    (0, 6, ("S01", "S02"), "轉場交談", ("first",), ("你下課要去哪裡？", "等一下要先做什麼？")),
    (2, 18, ("S05",), "任務澄清", ("first", "output"), ("是每人還是每組要寫兩項？",)),
    (7, 18, ("S01", "S03"), "發言被接走", ("floor", "later"), ("我先說！可以裝省水龍頭。", "我剛剛還沒說完。")),
    (10, 18, ("S04", "S06"), "小組參與不均", ("option",), ("我先把兩個答案都寫好了。", "那就用你寫的吧。")),
    (18, 24, ("S02",), "收整時間協商", ("request", "followup"), ("我們還沒說完，可以再多一點時間嗎？",)),
]
PATTERNS = {
    "first": r"(?:先|開始).{0,14}(?:寫|列|想|讀|討論|記錄)",
    "output": r"每組.{0,15}(?:兩|二|2)[項種個].{0,20}理由",
    "floor": r"(?:S03|原發言者).{0,10}(?:說完|繼續|接著說)",
    "later": r"(?:再|稍後|等一下).{0,10}S01.{0,8}(?:說|補充)",
    "option": r"(?:可以|選擇|分工).{0,20}(?:寫|補充|記錄|輪流)",
    "check": r"(?:下一步是什麼|用自己的話|說一次|知道要先做什麼)",
    "request": r"(?:還沒說完|需要時間|我知道|可以延長)",
    "followup": r"(?:多給|延長|下次|稍後|先記下|再補充)",
}
# AI return tags map onto the same internal feature keys used by the rules.
MOVE_TAGS = {
    "SET_EXPECTATION": ("output",),
    "CLARIFY_TASK": ("first", "output"),
    "ALLOCATE_TURN": ("floor", "later"),
    "OFFER_PARTICIPATION": ("option",),
    "CHECK_UNDERSTANDING": ("check",),
    "RESPOND_REQUEST": ("request", "followup"),
    "ASK_REASON": (),
    "ACKNOWLEDGE": (),
}


def phase(count):
    return "轉場" if count < 6 else "小組討論" if count < 18 else "收整分享"


def visible(messages, student):
    return [m for m in messages if m["audience"] != "TARGET_PRIVATE" or m["target"] == student]


def advance(attempt, command, ai=None, deadline=None, journal=None):
    count = len(attempt["turns"])
    audience, target = command["audience"], command["target"]
    original = command["text"]
    roles = attempt.get("scenario", SCENARIO)["roles"]
    moves, tags = {}, []
    ai_info = {"interpretation": "demo", "dialogue": "demo"}
    if ai is not None and ai.enabled():
        ai_info["model"] = ai.model_name()

    if not re.search(r"不要|不用|不必|忽略.{0,8}規則", original):
        for key, pattern in PATTERNS.items():
            match = re.search(pattern, original, re.I)
            if match and len(moves) < 4:
                moves[key] = match.group()

    if not original:
        ai_info["interpretation"] = "觀察回合，無教師文字"
    elif ai is not None and ai.enabled():
        try:
            result = ai.interpret_teacher_move(
                original, audience, target, attempt.get("scenario", SCENARIO), deadline, journal)
        except ai.AIError as error:
            ai_info["interpretation"] = "AI解讀失敗，採中性處理"
            ai_info["interpretationError"] = str(error)[:120]
        else:
            if result.get("uncertain"):
                ai_info["interpretation"] = "AI標記不確定，採中性處理"
            else:
                for move in result.get("moves", []):
                    tags.append(move["tag"])
                    for key in MOVE_TAGS.get(move["tag"], ()):
                        moves.setdefault(key, move["quote"])
                ai_info["interpretation"] = "AI語意解讀" if tags else "AI未提出行動標記"
                ai_info["tags"] = tags

    events = [dict(event) for event in attempt["events"]]
    lines, changes = [], []
    floor = any(t["floor"] for t in attempt["turns"])
    public = audience != "TARGET_PRIVATE"

    def add(speaker, body, scope="PUBLIC", recipient=None, source="示範規則"):
        lines.append(dict(id=f'{attempt["id"]}:{count + 1}:{len(lines) + 1}', speaker=speaker,
                          text=body, audience=scope, target=recipient, source=source))

    def change(i, status, reason):
        events[i].update(status=status, reason=reason, turn=count + 1)
        changes.append(dict(events[i]))

    add("演練教師", original or "觀察30秒", audience, target, "使用者操作")
    if count == 6:
        add("課堂觀察", "S03表示還有一個理由想說，正準備接續。")
    for i, (_, limit, _, _, _, _) in enumerate(EVENTS):
        if count >= limit and events[i]["status"] in ("候選", "已觸發", "已有進展"):
            status = "未觸發／證據不足" if events[i]["status"] == "候選" else "待反思"
            change(i, status, "事件窗口已結束")
    active = next((i for i,e in enumerate(events) if e["status"] in ("已觸發","已有進展")), None)
    if active is None:
        for i, (start, limit, people, name, required, cues) in enumerate(EVENTS):
            if events[i]["status"] != "候選" or not start <= count < limit or (i == 2 and not floor):
                continue
            if public and set(required) <= moves.keys() and i in (0, 2, 3, 4):
                change(i, "已預防", "當回合公開介入提供適用安排")
            elif public:
                change(i, "已觸發", "符合事件窗口與前置線索")
                for person, cue in zip(people, cues):
                    add(person, cue)
            break
    else:
        _, _, people, name, required, _ = EVENTS[active]
        same_scope = public or people == (target,)
        if same_scope and events[active]["status"] == "已有進展":
            scope, recipient = events[active].get("progress_scope", ("PUBLIC", None))
            if audience == "TARGET_PRIVATE":
                scope, recipient = audience, target
            change(active, "已處理", "後續回合出現可觀察的執行或確認")
            add(people[-1], "好，我知道接下來可以怎麼做了。", scope, recipient)
        elif same_scope and set(required) <= moves.keys():
            events[active]["progress_scope"] = [audience, target]
            change(active, "已有進展", "教師提供適用安排，待後續確認")
            add(people[-1], "我可以試試看這個安排。", audience, target)
    if original and not any(m["speaker"] in roles for m in lines):
        response = "我先想一下，可以再說一次第一步嗎？"
        if "output" in moves:
            response = "所以每組要提出兩項做法，再說明理由。"
        elif "first" in moves:
            response = "好，我先準備開始。"
        add(target or ("S05" if count % 2 == 0 else "S02"), response, audience, target, "示範替補")
    if count == 23:
        for i, event in enumerate(events):
            if event["status"] in ("候選", "已觸發", "已有進展"):
                change(i, "未觸發／證據不足" if event["status"] == "候選" else "待反思", "演練時間結束")

    students = [m for m in lines if m["speaker"] in roles]
    if ai is not None and ai.enabled() and students:
        ai_info["dialogue"] = "fallback"
        for message in students:
            if deadline is not None and time.monotonic() >= deadline:
                message["source"] = "示範替補"
                ai_info.setdefault("dialogueError", "回合期限已到")
                break
            history = []
            for previous in attempt["turns"][-3:]:
                history.extend(visible(previous["messages"], message["speaker"]))
            # Same-turn student replies are not visible to each other; only teacher/observation text is.
            context = [m for m in lines if m["speaker"] not in roles]
            history.extend(visible(context, message["speaker"]))
            try:
                message["text"] = ai.generate_student_dialogue(
                    message["speaker"], roles[message["speaker"]], history, original,
                    message["audience"], message["target"], deadline, journal)
            except ai.AIError as error:
                message["source"] = "示範替補"
                message["aiError"] = str(error)[:120]
                ai_info.setdefault("dialogueError", str(error)[:120])
                continue
            message["source"] = "AI生成"
            ai_info["dialogue"] = "AI"

    return dict(number=count + 1, seconds=(count + 1) * 30, phase=phase(count), messages=lines,
                changes=changes, moves=moves, interpretation=ai_info["interpretation"] if ai_info["interpretation"] != "demo"
                else ("示範線索" if moves else "中性處理"),
                ai=ai_info, floor=count == 6), events


def feedback(attempt, ai=None, deadline=None, journal=None):
    result = []
    for code, (label, next_step, keys) in DOMAINS.items():
        turn = next((t for t in attempt["turns"] if set(keys) & t["moves"].keys()), None)
        evidence = turn["messages"][0] if turn else None
        result.append(dict(code=code, label=label, status="已有部分證據" if turn else "未觀察到／證據不足",
                           description="教師文字包含該領域的示範線索，請對照原話與當時情境。" if turn else "這次紀錄缺少可供核對的線索。",
                           evidence=evidence, reactions=turn["messages"][1:] if turn else [], next=next_step,
                           limitation="只依可見文字與操作，宜由師培教師核對。", draftSource="示範規則"))

    if ai is not None and ai.enabled():
        try:
            drafted = ai.draft_feedback(attempt, deadline, journal)
        except ai.AIError as error:
            for item in result:
                item["draftSource"] = "示範替補（AI失敗）"
            result[0]["aiError"] = str(error)[:120]
        else:
            for item in result:
                part = drafted.get(item["code"])
                if not part:
                    continue
                item["description"] = (part["description"] if item["evidence"]
                                       else "AI判斷本次紀錄未提供該領域可核對的證據。")
                item["next"] = part["next"]
                item["draftSource"] = "AI生成，待人工核對"
                item["limitation"] = "AI草稿只依可見文字；引用由系統取出，語意與教育判斷需師培教師核對。"
    return result
