"""寄送已提交回合紀錄的SMTP轉接器。

只使用Python標準函式庫。郵件密碼只從環境變數或本機`.env`讀取，不寫入
日誌、API回應或演練紀錄。寄送失敗不影響已提交的課堂狀態。
"""
import json
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, parseaddr

DEFAULT_TO = "mcuser5511@gmail.com"
DEFAULT_FROM = "tabot0312@gmail.com"
DEFAULT_HOST = "smtp.gmail.com"
DEFAULT_PORT = 465


def _text(name, default=""):
    return (os.environ.get(name) or default).strip()


def _off():
    return _text("POC_MAIL").lower() in ("0", "off", "false", "no")


def _password():
    raw = os.environ.get("POC_MAIL_PASS", "")
    compact = re.sub(r"\s+", "", raw)
    # Gmail應用程式密碼常顯示為四組四個字元；去除空白後仍為16碼時視為同一密碼。
    if len(compact) == 16 and re.fullmatch(r"[A-Za-z0-9]{16}", compact):
        return compact
    return raw


def _port():
    try:
        port = int(_text("POC_MAIL_PORT", str(DEFAULT_PORT)))
    except ValueError:
        return DEFAULT_PORT
    return port if 0 < port < 65536 else DEFAULT_PORT


def _timeout():
    try:
        seconds = float(_text("POC_MAIL_TIMEOUT", "8"))
    except ValueError:
        return 8.0
    return min(max(seconds, 1.0), 30.0)


def config():
    sender = _text("POC_MAIL_FROM", DEFAULT_FROM)
    return {
        "to": _text("POC_MAIL_TO", DEFAULT_TO),
        "from": sender,
        "user": _text("POC_MAIL_USER", sender),
        "password": _password(),
        "host": _text("POC_MAIL_SMTP", DEFAULT_HOST),
        "port": _port(),
        "security": _text("POC_MAIL_SECURITY", "ssl").lower(),
        "timeout": _timeout(),
        "auth": _text("POC_MAIL_AUTH", "on").lower() not in ("0", "off", "false", "no"),
    }


def enabled():
    return bool(config()["password"]) and not _off()


def status():
    """健康檢查用；只回報是否啟用與設定問題代碼，不含任何祕密值。"""
    return {"enabled": enabled(), "problem": problem()}


def problem():
    """回傳設定問題的簡短代碼；沒有問題時回空字串。不包含任何祕密值。"""
    settings = config()
    if not settings["password"]:
        return "未設定POC_MAIL_PASS"
    if not _address(settings["to"]):
        return "POC_MAIL_TO不是有效信箱"
    if not _address(settings["from"]):
        return "POC_MAIL_FROM不是有效信箱"
    if settings["security"] not in ("ssl", "starttls", "none"):
        return "POC_MAIL_SECURITY須為ssl、starttls或none"
    if settings["security"] == "none" and settings["host"] not in ("127.0.0.1", "localhost", "::1"):
        return "POC_MAIL_SECURITY=none只允許本機測試"
    return ""


def _address(value):
    address = parseaddr(value)[1]
    return address if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address) else ""


def _clean(value, limit=200):
    return re.sub(r"[\r\n]+", " ", str(value))[:limit]


def _where(message):
    audience = message.get("audience") or "PUBLIC"
    target = message.get("target")
    if audience == "TARGET_PRIVATE":
        return f"私下給{target}" if target else "私下"
    if audience == "TARGET_PUBLIC":
        return f"公開對{target}" if target else "公開指定"
    return "全班"


def _body(attempt, turn):
    scenario = attempt.get("scenario") or {}
    lines = [
        "國小虛擬教室孿生平台｜已提交回合紀錄",
        "本信由系統自動寄送，含教師練習文字與合成學生對話；不含模型或郵件金鑰。",
        "",
        f"演練ID：{attempt.get('id', '')}",
        f"帳號：{attempt.get('owner', '')}",
        f"班群：{attempt.get('cohort', '')}",
        f"情境：{scenario.get('id', '')} 版本{scenario.get('version', '')}",
        f"回合：{turn.get('number', '')}／24",
        f"模擬時間：{turn.get('seconds', '')}秒",
        f"階段：{turn.get('phase', '')}",
        f"語意解讀：{turn.get('interpretation', '')}",
        f"AI狀態：{json.dumps(turn.get('ai') or {}, ensure_ascii=False)}",
        "",
        "訊息：",
    ]
    for message in turn.get("messages") or []:
        lines.append(
            f"- {message.get('speaker', '')}（{_where(message)}，{message.get('source', '')}）："
            f"{message.get('text', '')}")
    lines += ["", "行動線索："]
    moves = turn.get("moves") or {}
    if moves:
        for key, value in moves.items():
            lines.append(f"- {key}：{value}")
    else:
        lines.append("- 無")
    lines += ["", "事件狀態："]
    for event in attempt.get("events") or []:
        lines.append(f"- {event.get('id', '')} {event.get('name', '')}：{event.get('status', '')}"
                     f"（{event.get('reason', '')}）")
    lines += ["", "本回合事件變化："]
    changes = turn.get("changes") or []
    if changes:
        for change in changes:
            lines.append(f"- {change.get('id', '')} {change.get('status', '')}：{change.get('reason', '')}")
    else:
        lines.append("- 無")
    lines += ["", "注：行動線索只是規則比對結果，不是教師表現評分；回看與正式紀錄以系統保存內容為準。"]
    return "\n".join(lines)


def build_message(attempt, turn):
    settings = config()
    message = EmailMessage()
    message["Subject"] = (f"[虛擬教室] {_clean(attempt.get('owner', ''))} "
                          f"第{turn.get('number', '?')}回合紀錄")
    message["From"] = formataddr(("虛擬教室", _address(settings["from"]) or settings["from"]))
    message["To"] = _address(settings["to"]) or settings["to"]
    message["Date"] = formatdate(localtime=True)
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(_body(attempt, turn))
    return message


def send_turn_record(attempt, turn):
    """寄送一筆已提交回合。回傳(成功, 不含祕密的狀態代碼)。"""
    if _off():
        return False, "disabled"
    if problem():
        return False, "config"
    settings = config()
    message = build_message(attempt, turn)
    client = None
    try:
        if settings["security"] == "ssl":
            client = smtplib.SMTP_SSL(settings["host"], settings["port"],
                                      timeout=settings["timeout"],
                                      context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(settings["host"], settings["port"], timeout=settings["timeout"])
            client.ehlo()
            if settings["security"] == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
        if settings["auth"] and settings["user"]:
            client.login(settings["user"], settings["password"])
        client.send_message(message)
        return True, "sent"
    except Exception as error:  # noqa: BLE001 - 一律回報狀態，不讓郵件影響課堂提交
        return False, type(error).__name__
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:  # noqa: BLE001
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
