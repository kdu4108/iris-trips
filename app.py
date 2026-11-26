"""Iris Trips — ranked voting on the choir's 2027 festival destination.

Adapted from iris-ranking (song voting): same login, ballot model and
positional tabulation, scaled down to a handful of festivals.

Run:    python app.py create-admin <username> <pin>   # seed the first admin
        python app.py                                  # start the server
"""
import csv
import functools
import io
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import (Flask, abort, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash as _gph

import db
import tabulate as tab
from festivals import CODA_URL, FESTIVALS, IRIS_CONTRIBUTION_CHF

LOCAL_TZ = ZoneInfo("Europe/Zurich")


def hash_pin(pin):
    # pbkdf2 explicitly: macOS system Python 3.9 lacks hashlib.scrypt,
    # werkzeug's default.
    return _gph(pin, method="pbkdf2:sha256")


app = Flask(__name__)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True)

_boot = db.connect()
db.init_db(_boot)
app.secret_key = db.get_setting(_boot, "secret_key")
_boot.close()


# ---------- request plumbing ----------

def get_conn():
    if "conn" not in g:
        g.conn = db.connect()
    return g.conn


@app.teardown_appcontext
def close_conn(exc):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def current_user():
    uid = session.get("uid")
    if uid is None:
        return None
    return get_conn().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()


def login_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("landing"))
        g.user = user
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("landing"))
        if not user["is_admin"]:
            abort(403)
        g.user = user
        return f(*args, **kwargs)
    return wrapper


@app.template_global()
def asset(filename):
    """Static URL with an mtime cache-buster (phones cache CSS/JS for hours)."""
    try:
        v = int(os.stat(os.path.join(app.static_folder, filename)).st_mtime)
    except OSError:
        v = 0
    return url_for("static", filename=filename, v=v)


def local_deadline(close_at):
    """'Tue 25 Nov, 23:59' in Zurich time, or '' when there is no timer."""
    if not close_at:
        return ""
    try:
        dt = datetime.fromisoformat(close_at).astimezone(LOCAL_TZ)
    except ValueError:
        return ""
    return dt.strftime("%a %-d %b, %H:%M")


@app.context_processor
def inject_globals():
    conn = get_conn()
    close_at = db.get_setting(conn, "close_at")
    return {
        "me": current_user(),
        "voting_open": db.voting_is_open(conn),
        "close_at": close_at,
        "deadline": local_deadline(close_at),
        "reveal_open": db.reveal_is_open(conn),
        "coda_url": CODA_URL,
        "iris_chf": IRIS_CONTRIBUTION_CHF,
    }


# ---------- ballots <-> tabulate ----------

def user_groups(conn, user_id):
    """Ordered rank groups for one voter: [[festival_id, ...], ...]."""
    rows = conn.execute(
        "SELECT festival_id, position FROM ballot_items "
        "WHERE user_id = ? ORDER BY position, festival_id", (user_id,)).fetchall()
    groups, last = [], None
    for r in rows:
        if r["position"] != last:
            groups.append([])
            last = r["position"]
        groups[-1].append(r["festival_id"])
    return groups


def user_cant_go(conn, user_id):
    return [r["festival_id"] for r in conn.execute(
        "SELECT festival_id FROM cant_go WHERE user_id = ? ORDER BY festival_id",
        (user_id,))]


def full_groups(conn, user_id):
    """The tabulated ballot: the voter's ranking, then all their can't-go
    festivals as one group at the bottom. load_ballots() also marks them as
    zero-score, so each can't-go scores 0 however many are marked."""
    groups = user_groups(conn, user_id)
    cg = user_cant_go(conn, user_id)
    return groups + [cg] if cg else groups


def load_ballots(conn):
    """All voters' ballots as tabulate.Ballot (voter key = username)."""
    users = conn.execute("SELECT id, username FROM users").fetchall()
    return [tab.Ballot(voter=u["username"], groups=full_groups(conn, u["id"]),
                       zero=frozenset(user_cant_go(conn, u["id"])))
            for u in users]


def cant_go_counts(conn):
    return {r["festival_id"]: r["n"] for r in conn.execute(
        "SELECT festival_id, COUNT(*) n FROM cant_go GROUP BY festival_id")}


def all_festivals(conn):
    return conn.execute("SELECT * FROM festivals ORDER BY id").fetchall()


def festival_view(row):
    """Festival fields the UI needs, JSON-safe."""
    return {k: row[k] for k in ("id", "name", "place", "flag", "dates", "cost_chf",
                                "blurb", "hard_to_get_in", "url")}


# ---------- auth (when2meet-style self-service) ----------

@app.route("/")
def landing():
    if current_user():
        return redirect(url_for("vote"))
    return render_template("landing.html", error=request.args.get("error"))


@app.route("/method")
def method():
    return render_template("method.html")


@app.route("/auth", methods=["POST"])
def auth():
    username = (request.form.get("username") or "").strip()
    pin = request.form.get("pin") or ""
    if not username or len(username) > 40:
        return redirect(url_for("landing", error="Please enter a name."))
    if len(pin) < 4:
        return redirect(url_for("landing", error="PIN must be at least 4 characters."))
    conn = get_conn()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user is None:
        conn.execute(
            "INSERT INTO users (username, pin_hash, is_admin, created_at) VALUES (?,?,0,?)",
            (username, hash_pin(pin), db.utcnow()))
        conn.commit()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    elif not check_password_hash(user["pin_hash"], pin):
        return redirect(url_for("landing",
                                error="Wrong PIN for that name. (New voter? Pick an unused name.)"))
    session["uid"] = user["id"]
    session.permanent = True
    return redirect(url_for("vote"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("landing"))


# ---------- voter view ----------

def display_order(conn, user_id):
    """Unranked festivals are shown in a per-voter shuffle (stable across
    sessions), so no option benefits from always being listed first."""
    fests = list(all_festivals(conn))
    random.Random(f"iris-trips:{user_id}").shuffle(fests)
    return fests


COMMENT_MAX = 2000


def user_comment(conn, user_id):
    row = conn.execute("SELECT body FROM comments WHERE user_id = ?", (user_id,)).fetchone()
    return row["body"] if row else ""


def ballot_state(conn, user_id):
    return {"groups": user_groups(conn, user_id),
            "cant_go": user_cant_go(conn, user_id),
            "comment": user_comment(conn, user_id)}


@app.route("/vote")
@login_required
def vote():
    conn = get_conn()
    fests = [festival_view(f) for f in display_order(conn, g.user["id"])]
    return render_template("vote.html",
                           festivals_json=json.dumps(fests),
                           state_json=json.dumps(ballot_state(conn, g.user["id"])))


def _require_open(conn):
    if not db.voting_is_open(conn):
        abort(403, description="Voting is closed.")


def _renumber(conn, user_id):
    """Keep group ranks dense: 1..G."""
    rows = conn.execute(
        "SELECT festival_id, position FROM ballot_items "
        "WHERE user_id = ? ORDER BY position, festival_id", (user_id,)).fetchall()
    rank, last = 0, None
    for r in rows:
        if r["position"] != last:
            rank += 1
            last = r["position"]
        if r["position"] != rank:
            conn.execute(
                "UPDATE ballot_items SET position = ? WHERE user_id = ? AND festival_id = ?",
                (rank, user_id, r["festival_id"]))


def _remove(conn, user_id, festival_id):
    conn.execute("DELETE FROM ballot_items WHERE user_id = ? AND festival_id = ?",
                 (user_id, festival_id))
    _renumber(conn, user_id)


def _place(conn, user_id, festival_id, position):
    """Insert/move festival_id to 1-based rank `position` (strict)."""
    if conn.execute("SELECT 1 FROM festivals WHERE id = ?", (festival_id,)).fetchone() is None:
        abort(404)
    _remove(conn, user_id, festival_id)
    conn.execute("DELETE FROM cant_go WHERE user_id = ? AND festival_id = ?",
                 (user_id, festival_id))
    ngroups = len(user_groups(conn, user_id))
    position = max(1, min(int(position), ngroups + 1))
    conn.execute("UPDATE ballot_items SET position = position + 1 "
                 "WHERE user_id = ? AND position >= ?", (user_id, position))
    conn.execute("INSERT INTO ballot_items (user_id, festival_id, position, updated_at) "
                 "VALUES (?,?,?,?)", (user_id, festival_id, position, db.utcnow()))
    conn.commit()


@app.route("/api/rank", methods=["POST"])
@login_required
def api_rank():
    conn = get_conn()
    _require_open(conn)
    data = request.get_json(force=True)
    _place(conn, g.user["id"], int(data["festival_id"]), int(data["position"]))
    return jsonify(ballot_state(conn, g.user["id"]))


@app.route("/api/unrank", methods=["POST"])
@login_required
def api_unrank():
    conn = get_conn()
    _require_open(conn)
    data = request.get_json(force=True)
    _remove(conn, g.user["id"], int(data["festival_id"]))
    conn.commit()
    return jsonify(ballot_state(conn, g.user["id"]))


@app.route("/api/cant_go", methods=["POST"])
@login_required
def api_cant_go():
    """Mark (or unmark) a festival as one the voter absolutely can't attend.
    Marking takes it out of their ranking; unmarking returns it to the pool."""
    conn = get_conn()
    _require_open(conn)
    data = request.get_json(force=True)
    fid = int(data["festival_id"])
    if conn.execute("SELECT 1 FROM festivals WHERE id = ?", (fid,)).fetchone() is None:
        abort(404)
    if data.get("cant_go"):
        _remove(conn, g.user["id"], fid)
        conn.execute("INSERT OR IGNORE INTO cant_go (user_id, festival_id) VALUES (?,?)",
                     (g.user["id"], fid))
    else:
        conn.execute("DELETE FROM cant_go WHERE user_id = ? AND festival_id = ?",
                     (g.user["id"], fid))
    conn.commit()
    return jsonify(ballot_state(conn, g.user["id"]))


@app.route("/api/comment", methods=["POST"])
@login_required
def api_comment():
    """Save the voter's free-text comment (admins only ever see it).
    Empty text deletes it."""
    conn = get_conn()
    _require_open(conn)
    body = (request.get_json(force=True).get("body") or "").strip()
    if len(body) > COMMENT_MAX:
        abort(400, description=f"Comments are limited to {COMMENT_MAX} characters.")
    if body:
        conn.execute("INSERT INTO comments (user_id, body, updated_at) VALUES (?,?,?) "
                     "ON CONFLICT(user_id) DO UPDATE SET body = excluded.body, "
                     "updated_at = excluded.updated_at",
                     (g.user["id"], body, db.utcnow()))
    else:
        conn.execute("DELETE FROM comments WHERE user_id = ?", (g.user["id"],))
    conn.commit()
    return jsonify(ballot_state(conn, g.user["id"]))


def all_comments(conn):
    return conn.execute(
        "SELECT u.username, c.body, c.updated_at FROM comments c "
        "JOIN users u ON u.id = c.user_id ORDER BY c.updated_at DESC").fetchall()


@app.route("/api/headshots")
def api_headshots():
    # For the 🐣 easter egg: list of headshot filenames.
    # One photo per person: if someone has several (e.g. anna.jpeg and a
    # newer anna.avif), the most recently added file wins.
    d = os.path.join(app.static_folder, "headshots")
    exts = (".jpeg", ".jpg", ".png", ".avif", ".webp")
    newest = {}
    if os.path.isdir(d):
        for f in os.listdir(d):
            stem, ext = os.path.splitext(f)
            if ext.lower() not in exts:
                continue
            mtime = os.stat(os.path.join(d, f)).st_mtime
            if stem.lower() not in newest or mtime > newest[stem.lower()][0]:
                newest[stem.lower()] = (mtime, f)
    return jsonify(sorted(f for _, f in newest.values()))


# ---------- results (shared by admin view, reveal, exports) ----------

def distribution_view(places, cant_go, n_voters):
    """Stacked-bar segments for one festival: #1 … #n, can't go, unranked.
    Each segment's share is of all voters, so every bar has the same length."""
    unranked = max(0, n_voters - sum(places) - cant_go)
    segs = [{"key": f"p{k}", "label": f"#{k}", "n": c}
            for k, c in enumerate(places, start=1)]
    segs.append({"key": "cg", "label": "Can't go", "n": cant_go})
    segs.append({"key": "un", "label": "Didn't rank", "n": unranked})
    total = n_voters or 1
    for sg in segs:
        sg["pct"] = round(100 * sg["n"] / total, 2)
    return {"segs": [sg for sg in segs if sg["n"]], "n": n_voters}


SHORT_NAMES = {f["name"]: f.get("short", f["name"]) for f in FESTIVALS}


def ballot_rows(conn, n_options):
    """One row per voter for the interactive ballot table.
    cells[k] = festival ids at place k+1; code[fid] = the distribution
    segment ("p1".."pN", "cg") this voter's ballot puts fid in."""
    out = []
    for u in conn.execute("SELECT id, username FROM users ORDER BY username COLLATE NOCASE"):
        ranked = user_groups(conn, u["id"])
        cg = user_cant_go(conn, u["id"])
        if not ranked and not cg:
            continue
        cells = [[] for _ in range(n_options)]
        code = {}
        place = 0
        for grp in ranked:
            k = min(place, n_options - 1)
            cells[k].extend(grp)
            for fid in grp:
                code[fid] = f"p{k + 1}"
            place += len(grp)
        for fid in cg:
            code[fid] = "cg"
        out.append({"voter": u["username"], "cells": cells, "cant_go": cg, "code": code})
    return out


def results_context(conn):
    fests = all_festivals(conn)
    ids = [f["id"] for f in fests]
    ballots = load_ballots(conn)
    try:
        w = float(db.get_setting(conn, "shrinkage_w"))
    except ValueError:
        w = tab.DEFAULT_W
    results = tab.tabulate(ballots, ids, w=w)
    ordered = sorted(results.values(), key=lambda r: r.adjusted, reverse=True)
    tie_of = {}
    for gi, group in enumerate(tab.tie_groups(ordered, ballots), start=1):
        for fid in group:
            tie_of[fid] = gi

    # With ~5 options, "#1 votes" and "last-place votes" say more than a
    # top-5 count would (everything is in everyone's top 5).
    # Both count the voter's own ranking only: can't-go festivals are
    # neither a first choice nor a "last of the ones I'd go to".
    firsts = {fid: 0 for fid in ids}
    lasts = {fid: 0 for fid in ids}
    # places[fid][k] = voters who put fid in place k+1 of their own ranking
    places = {fid: [0] * len(ids) for fid in ids}
    for u in conn.execute("SELECT id FROM users"):
        ranked = user_groups(conn, u["id"])
        if ranked:
            for fid in ranked[0]:
                firsts[fid] += 1
        if len(ranked) >= 2:
            for fid in ranked[-1]:
                lasts[fid] += 1
        place = 0
        for grp in ranked:           # tied festivals share the higher place
            for fid in grp:
                places[fid][min(place, len(ids) - 1)] += 1
            place += len(grp)
    cant = cant_go_counts(conn)

    fest_by_id = {f["id"]: f for f in fests}
    notes = {r["festival_id"]: r["body"] for r in conn.execute("SELECT * FROM notes")}
    voters = [b for b in ballots if b.n > 0]
    n_voters = len(voters)

    rows = []
    for rank, res in enumerate(ordered, start=1):
        fid = res.song_id    # tabulate's generic "song" id = festival id
        rows.append({
            "rank": rank, "f": fest_by_id[fid], "res": res,
            "firsts": firsts[fid], "lasts": lasts[fid], "cant_go": cant.get(fid, 0),
            "tie_group": tie_of.get(fid),
            "dist": distribution_view(places[fid], cant.get(fid, 0), n_voters),
            "note": notes.get(fid, ""),
        })
    # Per-voter scores for the dot plot (can't-go = 0), plus how spread out they are.
    bscores = {b.voter: tab.ballot_scores(b) for b in voters}
    brows = ballot_rows(conn, len(ids))
    codes = {b["voter"]: b["code"] for b in brows}
    label = lambda c: "can't go" if c == "cg" else "#" + c[1:]
    dots = []
    for r in rows:
        fid = r["f"]["id"]
        pts = [{"v": v, "s": round(sc[fid], 4), "l": label(codes[v][fid])}
               for v, sc in bscores.items() if fid in sc]
        vals = [p["s"] for p in pts]
        mean = sum(vals) / len(vals) if vals else 0
        r["spread"] = (sum((x - mean) ** 2 for x in vals) / len(vals)) ** 0.5 if len(vals) > 1 else None
        dots.append({"fid": fid, "name": r["f"]["name"], "flag": r["f"]["flag"],
                     "short": SHORT_NAMES.get(r["f"]["name"], r["f"]["name"]),
                     "rank": r["rank"], "adj": round(r["res"].adjusted, 4), "pts": pts})
    spread_rows = [r for r in rows if r["spread"] is not None]
    divisive = max(spread_rows, key=lambda r: r["spread"]) if len(spread_rows) > 1 else None
    agreed = min(spread_rows, key=lambda r: r["spread"]) if len(spread_rows) > 1 else None

    return {"rows": rows, "w": w, "n_voters": len(voters),
            "dots_json": json.dumps(dots).replace("</", "<\\/"),
            "divisive": divisive, "agreed": agreed,
            "n_complete": sum(1 for b in voters if b.n >= len(ids)),
            "n_options": len(ids), "ballots": voters,
            "ballot_rows": brows,
            "twins": tab.taste_matches(voters, min_overlap=3),
            "short": {f["id"]: SHORT_NAMES.get(f["name"], f["name"]) for f in fests},
            "fest_by_id": fest_by_id}


@app.route("/admin")
@admin_required
def admin_results():
    conn = get_conn()
    comments = all_comments(conn)
    return render_template("admin_results.html", **results_context(conn),
                           comments=comments,
                           comment_by={c["username"]: c["body"] for c in comments})


@app.route("/admin/setw", methods=["POST"])
@admin_required
def admin_setw():
    try:
        w = float(request.form.get("w", "3"))
        if w < 0:
            raise ValueError
    except ValueError:
        abort(400)
    db.set_setting(get_conn(), "shrinkage_w", str(w))
    return redirect(url_for("admin_results"))


@app.route("/admin/festival/<int:fid>/note", methods=["POST"])
@admin_required
def admin_festival_note(fid):
    conn = get_conn()
    if conn.execute("SELECT 1 FROM festivals WHERE id = ?", (fid,)).fetchone() is None:
        abort(404)
    conn.execute("INSERT INTO notes (festival_id, body, updated_at) VALUES (?,?,?) "
                 "ON CONFLICT(festival_id) DO UPDATE SET body = excluded.body, "
                 "updated_at = excluded.updated_at",
                 (fid, request.form.get("body", "").strip(), db.utcnow()))
    conn.commit()
    return redirect(url_for("admin_results"))


# ---------- admin: users ----------

@app.route("/admin/users")
@admin_required
def admin_users():
    conn = get_conn()
    users = conn.execute(
        """SELECT u.*,
             (SELECT COUNT(*) FROM ballot_items b WHERE b.user_id = u.id) AS ranked_ct,
             (SELECT COUNT(*) FROM cant_go c WHERE c.user_id = u.id) AS cant_ct
           FROM users u ORDER BY u.username COLLATE NOCASE""").fetchall()
    return render_template("admin_users.html", users=users,
                           n_options=len(all_festivals(conn)))


@app.route("/admin/users/<int:uid>/reset_pin", methods=["POST"])
@admin_required
def admin_reset_pin(uid):
    pin = request.form.get("pin") or ""
    if len(pin) < 4:
        abort(400, description="PIN must be at least 4 characters.")
    conn = get_conn()
    conn.execute("UPDATE users SET pin_hash = ? WHERE id = ?", (hash_pin(pin), uid))
    conn.commit()
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/promote", methods=["POST"])
@admin_required
def admin_promote(uid):
    conn = get_conn()
    conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (uid,))
    conn.commit()
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/delete_ballot", methods=["POST"])
@admin_required
def admin_delete_ballot(uid):
    conn = get_conn()
    conn.execute("DELETE FROM ballot_items WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM cant_go WHERE user_id = ?", (uid,))
    conn.execute("DELETE FROM comments WHERE user_id = ?", (uid,))
    conn.commit()
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/delete_account", methods=["POST"])
@admin_required
def admin_delete_account(uid):
    if uid == g.user["id"]:
        abort(400, description="You cannot delete your own account.")
    conn = get_conn()
    conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    conn.commit()
    return redirect(url_for("admin_users"))


# ---------- admin: voting control ----------

@app.route("/admin/voting", methods=["GET"])
@admin_required
def admin_voting():
    conn = get_conn()
    return render_template("admin_voting.html",
                           open_flag=db.get_setting(conn, "voting_open") == "1",
                           reveal_flag=db.reveal_is_open(conn))


@app.route("/admin/voting/open", methods=["POST"])
@admin_required
def admin_voting_open():
    """Open voting with an optional deadline: either a local date-time
    (Zurich) or a number of hours from now. Re-opening replaces the timer."""
    conn = get_conn()
    until = (request.form.get("until") or "").strip()
    hours = (request.form.get("hours") or "").strip()
    close = None
    try:
        if until:
            close = datetime.fromisoformat(until).replace(tzinfo=LOCAL_TZ)
        elif hours:
            close = datetime.now(timezone.utc) + timedelta(hours=float(hours))
    except ValueError:
        abort(400)
    db.set_setting(conn, "close_at",
                   close.astimezone(timezone.utc).isoformat() if close else "")
    db.set_setting(conn, "voting_open", "1")
    return redirect(url_for("admin_voting"))


@app.route("/admin/voting/close", methods=["POST"])
@admin_required
def admin_voting_close():
    conn = get_conn()
    db.set_setting(conn, "voting_open", "0")
    db.set_setting(conn, "close_at", "")
    return redirect(url_for("admin_voting"))


@app.route("/admin/reveal/open", methods=["POST"])
@admin_required
def admin_reveal_open():
    # Publishing results freezes them: close voting and clear any timer.
    conn = get_conn()
    db.set_setting(conn, "voting_open", "0")
    db.set_setting(conn, "close_at", "")
    db.set_setting(conn, "reveal_open", "1")
    return redirect(url_for("admin_voting"))


@app.route("/admin/reveal/close", methods=["POST"])
@admin_required
def admin_reveal_close():
    db.set_setting(get_conn(), "reveal_open", "0")
    return redirect(url_for("admin_voting"))


# ---------- reveal: public results ----------

@app.route("/reveal")
def reveal():
    """Public once enabled; admins may always preview. Admin notes stay out."""
    conn = get_conn()
    user = current_user()
    if not db.reveal_is_open(conn) and not (user and user["is_admin"]):
        return redirect(url_for("landing"))
    ctx = results_context(conn)
    countdown = [{
        "rank": r["rank"], "name": r["f"]["name"], "place": r["f"]["place"],
        "flag": r["f"]["flag"], "dates": r["f"]["dates"],
        "adjusted": round(r["res"].adjusted, 3), "firsts": r["firsts"],
        "cant_go": r["cant_go"],
        "tied_with_prev": r["tie_group"] is not None and any(
            o["rank"] == r["rank"] + 1 and o["tie_group"] == r["tie_group"]
            for o in ctx["rows"]),
    } for r in reversed(ctx["rows"])]
    return render_template(
        "reveal.html", **ctx,
        countdown_json=json.dumps(countdown).replace("</", "<\\/"))


# ---------- admin: CSV export ----------

def _csv_response(filename, header, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    return app.response_class(
        buf.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.route("/admin/export/ballots.csv")
@admin_required
def export_ballots():
    conn = get_conn()
    names = {f["id"]: f["name"] for f in all_festivals(conn)}
    rows = []
    for u in conn.execute("SELECT id, username FROM users"):
        slots = tab.ballot_slots(tab.Ballot(u["username"], user_groups(conn, u["id"])))
        cant = set(user_cant_go(conn, u["id"]))
        for fid, name in names.items():
            pos = (f"{slots[fid]:g}" if fid in slots
                   else "cant_go" if fid in cant else "unranked")
            rows.append([u["username"], name, pos])
    return _csv_response("ballots.csv", ["voter", "festival", "position"], rows)


@app.route("/admin/export/comments.csv")
@admin_required
def export_comments():
    rows = [[c["username"], c["body"], c["updated_at"]] for c in all_comments(get_conn())]
    return _csv_response("comments.csv", ["voter", "comment", "updated_at"], rows)


@app.route("/admin/export/results.csv")
@admin_required
def export_results():
    ctx = results_context(get_conn())
    rows = [[r["rank"], r["f"]["name"], r["f"]["place"],
             "" if r["res"].raw is None else round(r["res"].raw, 4),
             round(r["res"].adjusted, 4), r["res"].coverage, r["firsts"], r["lasts"], r["cant_go"]]
            for r in ctx["rows"]]
    return _csv_response(
        "results.csv",
        ["rank", "festival", "place", "raw_score", "adjusted_score", "coverage",
         "first_place_votes", "last_place_votes", "cant_go"], rows)


# ---------- CLI ----------

def create_admin(username, pin):
    conn = db.connect()
    db.init_db(conn)
    existing = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if existing:
        conn.execute("UPDATE users SET pin_hash = ?, is_admin = 1 WHERE id = ?",
                     (hash_pin(pin), existing["id"]))
    else:
        conn.execute(
            "INSERT INTO users (username, pin_hash, is_admin, created_at) VALUES (?,?,1,?)",
            (username, hash_pin(pin), db.utcnow()))
    conn.commit()
    print(f"Admin account ready: {username}")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "create-admin":
        if len(sys.argv) != 4:
            sys.exit("Usage: python app.py create-admin <username> <pin>")
        create_admin(sys.argv[2], sys.argv[3])
    else:
        app.run(host="0.0.0.0", port=int(sys.argv[1]) if len(sys.argv) > 1 else 5000,
                debug=False)
