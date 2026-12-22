"""Notes and the pad: rows, versions, positions, purge."""

import re

from .config import site, HUMAN, IMAGE_TOKEN_RE
from .util import ApiError, is_drift, is_large_change, new_id, now


# ---------------------------------------------------------------- doc helpers

def snippet(text, n=None):
    if n is None:
        n = site().rules.snippet_chars
    text = IMAGE_TOKEN_RE.sub("[图片]", text or "")
    return re.sub(r"\s+", " ", text).strip()[:n]


def doc_row(c, doc_id, include_deleted=False):
    r = c.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not r or (r["deleted_at"] and not include_deleted):
        raise ApiError(404, "笔记不存在或已删除")
    return r


def folder_path(c, folder_id):
    names = []
    seen = set()
    while folder_id and folder_id not in seen:
        seen.add(folder_id)
        f = c.execute("SELECT id, parent_id, name FROM folders WHERE id=?", (folder_id,)).fetchone()
        if not f:
            break
        names.append(f["name"])
        folder_id = f["parent_id"]
    return "/".join(reversed(names))


def doc_public(r, full=True):
    d = {
        "id": r["id"], "kind": r["kind"], "title": r["title"], "folder_id": r["folder_id"],
        "rev": r["rev"], "position": r["position"], "created_at": r["created_at"],
        "updated_at": r["updated_at"], "editor_name": r["editor_name"] or "",
        "editor_is_agent": bool(r["editor"] and r["editor"] != HUMAN),
        "length": len(r["content"]),
    }
    if r["deleted_at"]:
        d["deleted_at"] = r["deleted_at"]
    if full:
        d["content"] = r["content"]
    else:
        d["snippet"] = snippet(r["content"])
    return d


def latest_version(c, doc_id):
    return c.execute("SELECT * FROM versions WHERE doc_id=? ORDER BY id DESC LIMIT 1", (doc_id,)).fetchone()


def snapshot(c, r, reason):
    """Back up the doc's current state. Returns version id or None when there is nothing new to keep."""
    if not r["content"] and (r["kind"] == "pad" or not r["title"]):
        return None
    last = latest_version(c, r["id"])
    if last and last["title"] == r["title"] and last["content"] == r["content"]:
        return None
    cur = c.execute(
        "INSERT INTO versions(doc_id, title, content, created_at, reason, editor, editor_name, doc_rev) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (r["id"], r["title"], r["content"], now(), reason, r["editor"], r["editor_name"], r["rev"]))
    c.execute("DELETE FROM versions WHERE doc_id=? AND id NOT IN "
              "(SELECT id FROM versions WHERE doc_id=? ORDER BY id DESC LIMIT ?)",
              (r["id"], r["id"], site().rules.versions))
    return cur.lastrowid


def clean_title(t, previous=""):
    if t is None:
        return None
    if not isinstance(t, str):
        raise ApiError(400, "title 必须是字符串")
    t = t.replace("\r", "").replace("\n", " ")
    if len(t) > max(site().rules.title_chars, len(previous)):
        raise ApiError(400, "标题过长（最多 %d 字）" % site().rules.title_chars)
    return t


def clean_content(t, previous=""):
    if t is None:
        return None
    if not isinstance(t, str):
        raise ApiError(400, "content 必须是字符串")
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    if len(t) > max(site().rules.content_chars, len(previous)):
        raise ApiError(413, "内容过长（最多 %d 字符）" % site().rules.content_chars)
    return t


def write_doc(c, r, title, content, editor, editor_name, base_rev=None):
    if base_rev is not None:
        try:
            base_rev = int(base_rev)
        except (TypeError, ValueError):
            raise ApiError(400, "base_rev 必须是整数")
        if base_rev != r["rev"]:
            raise ApiError(409, "内容已被其他人修改，请基于最新版本重试", {"doc": doc_public(r)})
    # A lowered limit must not block edits to unrelated fields or shortening old notes.
    title = clean_title(title, r["title"])
    content = clean_content(content, r["content"])
    if title is None or r["kind"] == "pad":
        title = r["title"]
    if content is None:
        content = r["content"]
    if title == r["title"] and content == r["content"]:
        return r, None
    old_text = r["title"] + "\n" + r["content"]
    new_text = title + "\n" + content
    reason = None
    if r["editor"] and r["editor"] != editor:
        reason = "编辑者切换：%s → %s" % (r["editor_name"] or "?", editor_name)
    elif is_large_change(old_text, new_text):
        reason = "大范围修改前备份"
    else:
        last = latest_version(c, r["id"])
        if last:
            base = last["title"] + "\n" + last["content"]
        else:
            base = (r["title"] if r["kind"] == "pad" else "") + "\n"
        if is_drift(base, new_text):
            reason = "累计修改备份"
    vid = snapshot(c, r, reason) if reason else None
    c.execute("UPDATE docs SET title=?, content=?, rev=rev+1, updated_at=?, editor=?, editor_name=? WHERE id=?",
              (title, content, now(), editor, editor_name, r["id"]))
    return doc_row(c, r["id"]), vid


def version_row(db, doc_id, vid):
    row = db.execute("SELECT * FROM versions WHERE id=? AND doc_id=?", (int(vid), doc_id)).fetchone()
    if not row:
        raise ApiError(404, "历史版本不存在")
    return row


def restore_version(c, r, vid, editor, editor_name):
    v = version_row(c, r["id"], vid)
    snapshot(c, r, "恢复历史版本前备份")
    title = r["title"] if r["kind"] == "pad" else v["title"]
    c.execute("UPDATE docs SET title=?, content=?, rev=rev+1, updated_at=?, editor=?, editor_name=? WHERE id=?",
              (title, v["content"], now(), editor, editor_name, r["id"]))
    return doc_row(c, r["id"])


def version_public(v, full=False):
    d = {
        "id": v["id"], "created_at": v["created_at"], "reason": v["reason"] or "",
        "editor_name": v["editor_name"] or "", "title": v["title"], "length": len(v["content"]),
        "preview": snippet(v["content"], site().rules.version_preview), "doc_rev": v["doc_rev"],
    }
    if full:
        d["content"] = v["content"]
    return d


def new_position(c):
    r = c.execute("SELECT MIN(position) AS p FROM docs WHERE kind='note'").fetchone()
    return (r["p"] if r["p"] is not None else 0) - 1


def create_note(c, title, content, folder_id, editor, editor_name):
    title = clean_title(title) or ""
    content = clean_content(content) or ""
    if folder_id and not c.execute("SELECT 1 FROM folders WHERE id=?", (folder_id,)).fetchone():
        raise ApiError(400, "文件夹不存在")
    t = now()
    nid = new_id()
    c.execute("INSERT INTO docs(id, kind, folder_id, title, content, rev, position, created_at, updated_at, editor, editor_name) "
              "VALUES(?, 'note', ?, ?, ?, 1, ?, ?, ?, ?, ?)",
              (nid, folder_id or None, title, content, new_position(c), t, t, editor, editor_name))
    return doc_row(c, nid)


def folder_descendants(c, folder_id):
    out = [folder_id]
    i = 0
    while i < len(out):
        for r in c.execute("SELECT id FROM folders WHERE parent_id=?", (out[i],)):
            if r["id"] not in out:
                out.append(r["id"])
        i += 1
    return out


def purge_docs(c, ids):
    for did in ids:
        c.execute("DELETE FROM versions WHERE doc_id=?", (did,))
        c.execute("DELETE FROM connection_docs WHERE doc_id=?", (did,))
        c.execute("DELETE FROM docs WHERE id=? AND kind IN ('note', 'agent')", (did,))


def image_keys_in(text):
    return set(IMAGE_TOKEN_RE.findall(text or ""))


def versions_of(db, doc_id):
    return [version_public(v) for v in db.execute("SELECT * FROM versions WHERE doc_id=? ORDER BY id DESC", (doc_id,))]
