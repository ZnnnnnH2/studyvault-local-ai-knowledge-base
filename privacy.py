"""脱敏规则：导入、分享、小组同步和发布语料共用一套。

分两级：

- 凭据（``scrub_credentials``）：密码、各类 API 密钥和令牌、私钥、带口令的链接、代理分享链接。
  导入时就替换成 ``<已脱敏>``，个人库里也不保留。
- 个人信息（``PERSONAL_PATTERNS``）：邮箱、手机号、身份证号、学号、自我介绍里的姓名、
  IP 地址、主目录里的用户名、微信号和 QQ 号。个人库里保留原文，
  分享到小组或发布语料时才隐去，分享时可以逐条选择保留。

每条个人信息规则的第 1 个分组就是要隐去的那一段，调用方据此计算位置。
另外可以在仓库外放一份本机词表（每行一个词，见 ``load_local_terms``），
写真实姓名、学校、主机名这类规则认不出的词。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import regex

CREDENTIAL = "<已脱敏>"

# ---- 凭据 ----------------------------------------------------------------
# 口令类：说“密码是 xxx”也算，但值必须以半角字符开头，免得把“密码是由……”当成口令。
PASSWORD_VALUE = re.compile(r"(?i)(password|passwd|密码|口令)\s*(?:[:=：]|是|为)\s*([!-~][^\s,，;；\"']*)")
# 其他字段名（token、key、secret……）在学习对话里很常见，只认“名称=值”且值像密钥的写法。
FIELD_VALUE = re.compile(r"(?i)\b(api[\s_-]*key|[a-z0-9_]+_key|access[\s_-]*key|token|authorization|secret|credential|cookie)"
                         r"\s*[:=：]\s*(?:bearer\s+)?([A-Za-z0-9_\-.+/=~]{6,})")
PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----.*?(?:-----END (?:[A-Z ]+ )?PRIVATE KEY-----|\Z)", re.S)
TOKENS = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"(?:sk|tp|rk|pk)-[A-Za-z0-9_-]{12,}"        # OpenAI / DeepSeek / Stripe 风格
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|xox[abpors]-[A-Za-z0-9-]{10,}"             # Slack
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"    # AWS / Google
    r"|hf_[A-Za-z0-9]{30,}"                       # Hugging Face
    r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"  # JWT
    r")")
BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")
# 代理分享链接整条都是凭据：协议后面跟的是 UUID、密码或 base64 后的整份配置。
PROXY_LINK = re.compile(r"(?i)\b(?:vless|vmess|trojan|ssr?|hysteria2?|hy2|tuic|socks5?|wireguard|anytls)://[^\s\"'<>，。）)]+")
URL_PASSWORD = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@\"']+):[^\s/@\"']+@")
SSH_PASS = re.compile(r"(?i)(sshpass\s+-p\s*)(\S+)")


def scrub_credentials(text: str) -> str:
    """Replace secrets with ``<已脱敏>``. Deterministic and idempotent."""
    text = PRIVATE_KEY.sub(CREDENTIAL, text)
    text = PROXY_LINK.sub(CREDENTIAL, text)
    text = URL_PASSWORD.sub(lambda m: f"{m.group(1)}:{CREDENTIAL}@", text)
    text = SSH_PASS.sub(lambda m: m.group(1) + CREDENTIAL, text)
    text = PASSWORD_VALUE.sub(lambda m: m.group(0) if m.group(2).startswith(CREDENTIAL) else f"{m.group(1)}={CREDENTIAL}", text)
    text = FIELD_VALUE.sub(lambda m: f"{m.group(1)}={CREDENTIAL}", text)
    text = BEARER.sub(CREDENTIAL, text)
    return TOKENS.sub(CREDENTIAL, text)


# ---- 个人信息 ------------------------------------------------------------
# 全角字母数字、各种空格和连字符先折成半角再匹配，长度不变，位置可以直接对回原文。
FOLD = {cp: cp - 0xFEE0 for cp in range(0xFF01, 0xFF5F)}
FOLD.update({ord(c): ord(" ") for c in "\u00a0\u202f\u3000"})
FOLD.update({ord(c): ord("-") for c in "‐‑–—"})

FIELD_GAP = r"[ \t]*(?:为|是)?[ \t:#=]*"
NAME_CHAR = r"(?:(?!同学|老师|学生编号|学号|手机号|电话|邮箱)\p{Script=Han})"
NAME_INTRO = (r"(?:(?:学生姓名|姓名)(?:[ \t]*(?:为|是)[ \t:#=]*|[ \t:#=]+|"
              r"(?!(?:为|是|与|和|及|或|等|列|字段|需要|可以|不能为空|分组|排序|匹配|的|一|作为|进行|对|来|去|都|也|就|不)))|(?:我的名字(?:是|为)|我叫)[ \t:#=]*)")
EMAIL_LOCAL = r"a-z0-9.!#$%&'*+/=?^_`{|}~-"
OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
# 回环、本机、私有网段和文档示例地址不算个人信息。
NOT_PUBLIC_IP = r"(?!(?:127|0|10|255)\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.)"
HOME_USER = r"(?!(?:Public|Default|All Users|Default User|<用户>|user|username|you|me|runner|root|ubuntu)(?![A-Za-z0-9._-]))([A-Za-z0-9._-]{2,64})"

PERSONAL_PATTERNS = [
    ("邮箱", re.compile(rf"(?<![{EMAIL_LOCAL}])([{EMAIL_LOCAL}]+@[a-z0-9.-]+\.[a-z]{{2,}})(?![a-z0-9-])", re.ASCII | re.I)),
    ("身份证号", re.compile(r"(?<![0-9])([1-9][0-9]{16}[0-9Xx])(?![0-9Xx])")),
    ("学号", re.compile(r"(?:学生编号|学号|student[ \t]*id)" + FIELD_GAP + r"([a-z0-9][a-z0-9_-]{3,63})(?![a-z0-9_-])", re.ASCII | re.I)),
    ("手机号", re.compile(r"(?<!\d)((?:(?:\(\+86\)|\+86|0086|86(?=[ \t-]))[ \t-]?)?"
                       r"1[3-9][0-9][ \t-]?(?:[0-9]{4}|\*{4})[ \t-]?[0-9]{4})(?!\d)")),
    ("姓名", regex.compile(NAME_INTRO + r"(?!字段|列名|数据库|不能为空)" +
                          rf"((?:{NAME_CHAR}{{1,12}}[·•・]){{1,3}}{NAME_CHAR}{{1,12}}|{NAME_CHAR}{{2,4}})")),
    ("IP 地址", re.compile(rf"(?<![\d.])({NOT_PUBLIC_IP}{OCTET}\.{OCTET}\.{OCTET}\.{OCTET})(?![\d.]*\d)")),
    ("IP 地址", re.compile(r"(?<![0-9A-Fa-f:])((?:[0-9A-Fa-f]{1,4}:){3,7}(?::?[0-9A-Fa-f]{1,4}){1,4})(?![0-9A-Fa-f:])")),
    ("用户名", re.compile(r"(?i)(?:/home/|/Users/|[A-Z]:[\\/]+Users[\\/]+)" + HOME_USER)),
    ("用户名", re.compile(r"(?i)(?<![A-Za-z0-9])-home-" + HOME_USER.replace("{2,64})", "{2,64}?)(?=-|/|$)"))),
    ("微信号", re.compile(r"(?i)\b(wxid_[a-z0-9]{6,})\b|(?:微信号?|wechat)" + FIELD_GAP + r"([a-z][a-z0-9_-]{5,19})(?![a-z0-9_-])")),
    ("QQ 号", re.compile(r"(?i)(?:QQ号?|qq)" + FIELD_GAP + r"([1-9][0-9]{4,11})(?!\d)")),
]


def personal_spans(text: str, patterns=None) -> list[tuple[int, int, str]]:
    """Non-overlapping (start, end, label) spans; earlier rules win."""
    scan = text if text.isascii() else text.translate(FOLD)
    spans: list[tuple[int, int, str]] = []
    for label, pattern in patterns or PERSONAL_PATTERNS:
        for match in pattern.finditer(scan):
            group = next((g for g in range(1, (pattern.groups or 0) + 1) if match.group(g)), None)
            if group is None:
                continue
            start, end = match.span(group)
            if not any(a < end and start < b for a, b, _ in spans):
                spans.append((start, end, label))
    return sorted(spans)


def hide(label: str) -> str:
    return f"〔{label}已隐去〕"


def redact(text: str, terms: list[str] | None = None) -> tuple[str, list[str]]:
    """Scrub credentials, then personal identifiers and local terms. Returns the text and the kinds hidden."""
    labels: list[str] = []
    cleaned = scrub_credentials(text)
    if cleaned != text:
        labels.append("凭据")
    spans = personal_spans(cleaned)
    for term in terms or []:
        for match in re.finditer(re.escape(term), cleaned, re.I):
            if not any(a < match.end() and match.start() < b for a, b, _ in spans):
                spans.append((match.start(), match.end(), "身份信息"))
    for start, end, label in sorted(spans, reverse=True):
        cleaned = cleaned[:start] + hide(label) + cleaned[end:]
        labels.append(label)
    return cleaned, sorted(set(labels), key=labels.index)


LOCAL_TERMS = Path(os.getenv("STUDYVAULT_PRIVATE_TERMS", Path(__file__).resolve().parent / ".private_terms.local"))


def load_local_terms(path: Path | None = None) -> list[str]:
    """本机词表：每行一个词，# 开头是注释。文件被 .gitignore 排除，词表本身不能进仓库。"""
    path = path or LOCAL_TERMS
    if not path.exists():
        return []
    terms = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    # 长词先替换，免得短词把长词拆开。
    return sorted({t for t in terms if t and not t.startswith("#")}, key=len, reverse=True)
