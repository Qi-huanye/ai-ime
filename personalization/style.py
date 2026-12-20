"""Local sentence habits. No free-form prefix, application ID or transcript on disk."""
from hashlib import blake2b, sha256
import math
import re

from .vocabulary import TERMS, SCOPES

# Only these public fragments can be reconstructed for training. Other prefixes
# contribute an installation-specific fingerprint and possibly a broad topic.
FRAMES = set("""
我想 我想要 我觉得 我认为 我需要 我希望 我准备 我打算 我们 想要 可以 能不能
是不是 有没有 应该 可能 需要 这个 那个 这是 你的 我的 自己 怎么 如何 为什么
麻烦 麻烦你 帮我 请帮我 请用 请先 记得 建议 注意 试试 直接 先把 然后 继续
正在 开始 准备 正在做 完成 已经 还要 一起 今天 明天 现在 刚才 之前 之后 下次
打开 查看 更新 修改 调整 检查 测试 运行 显示 提示 选择 使用 安装 连接 发送
进行 提交 下载 调用 设置 添加 生成 点击 换个 更换 一台 一个 一份 有点 非常
""".split()) | {w for w in TERMS if 2 <= len(w) <= 5}
HINTS = {s + "，" for s in SCOPES if s != "通用"}
# Stable IDs prevent copying even a public suffix verbatim into preferences.
LABELS = {sha256(f.encode()).hexdigest()[:16]: f for f in FRAMES | HINTS}
IDS = {v:k for k,v in LABELS.items()}
SCHEMA = """code TEXT, scene TEXT, signature BLOB, frame TEXT, full TEXT,
            word TEXT, rival TEXT, votes INTEGER, changed INTEGER,
            PRIMARY KEY(code,scene,signature)"""


def cue(db, prefix, scene):
    tail = prefix.rsplit("，", 1)[-1]
    if not re.fullmatch("[一-鿿]{2,16}", tail):
        return None
    frame = next((tail[-n:] for n in range(min(len(tail), 5), 1, -1)
                  if tail[-n:] in FRAMES), "")
    if not frame and scene != "通用":
        frame = scene + "，"
    salt = db.execute("SELECT salt FROM style_key").fetchone()[0]
    sig = blake2b(tail[-4:].encode(), key=salt, digest_size=16).digest()
    return sig, IDS.get(frame, "")


def remember(db, key, scene, prefix, full, word, rival, corrected, now):
    if not (1 <= len(word) == len(rival) <= 4 and full):
        return
    item = cue(db, prefix, scene)
    if not item:
        return
    sig, frame = item
    db.execute("""INSERT INTO contexts VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(code,scene,signature) DO UPDATE SET
        votes=CASE WHEN word=excluded.word AND rival=excluded.rival
                       AND changed>excluded.changed-2592000
                   THEN min(12,votes+excluded.votes) ELSE excluded.votes END,
        word=excluded.word,rival=excluded.rival,full=excluded.full,
        frame=excluded.frame,changed=excluded.changed""",
        (key, scene, sig, frame, full, word, rival, 2 if corrected else 1, now))
    db.execute("DELETE FROM contexts WHERE rowid IN (SELECT rowid FROM contexts "
               "ORDER BY changed DESC,rowid DESC LIMIT -1 OFFSET 1024)")


def adjust(db, key, scene, prefix, bias, now):
    item = cue(db, prefix, scene)
    if not item:
        return
    sig, frame = item
    # Exact suffix wins. A public frame can generalize only with agreement.
    rows = db.execute("""SELECT signature,word,rival,votes,changed FROM contexts
        WHERE code=? AND scene=? AND (signature=? OR frame=?)""",
        (key, scene, sig, frame if LABELS.get(frame) in FRAMES else "-")).fetchall()
    exact = [r for r in rows if r[0] == sig]
    if not exact and (len(rows) < 2 or len({r[1:3] for r in rows}) != 1):
        return
    rows = exact or rows
    _, word, rival, _, _ = rows[0]
    support = sum(n * .5 ** (max(0, now-t)/2592000) for _, _, _, n, t in rows)
    strength = min(1., .55 * math.log1p(support)) * (1. if exact else .65)
    if len(word) == 1:
        strength *= .45
    # Attenuate a conflicting broad topic preference instead of accumulating it.
    for w, sign in ((word, 1), (rival, -1)):
        old = bias.get(w, 0.)
        bias[w] = max(-1.2, min(1.2, old * (1-strength) + sign*strength))
