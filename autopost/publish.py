#!/usr/bin/env python3
"""Izium Taxi autopost: publishes due items from schedule.json to Threads and Instagram,
and adds the bot-link reply under Threads posts once they reach 100 views.

Env: THREADS_TOKEN, IG_TOKEN (GitHub Actions secrets). DRY_RUN=1 = only print.
State (what is already published) is kept in state.json, committed back by the workflow.
"""
import json, os, sys, time, datetime as dt, urllib.request, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = "https://raw.githubusercontent.com/vova33579-source/izium-taxi-media/main/"
TH = "https://graph.threads.net/v1.0"
FB = "https://graph.facebook.com/v21.0"
IG_USER = "17841410774807209"
WINDOW_H = 8          # publish late items up to 8 h after their time, never older
LINK_VIEWS = 1000     # user rule 22.12: bot link only after 1000+ views (Threads; IG views not readable via API)
DRY = os.environ.get("DRY_RUN") == "1"
def _clean(t):
    t = (t or "").strip().strip('"').strip("'").strip()
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    for pre in ("T=", "I="):
        if t.startswith(pre):
            t = t[2:].strip().strip("'").strip('"')
    return "".join(t.split())


TT = _clean(os.environ.get("THREADS_TOKEN"))
IT = _clean(os.environ.get("IG_TOKEN"))


def call(method, url, data=None, bearer=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method=method)
    if bearer:
        req.add_header("Authorization", "Bearer " + bearer)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code} {e.read()[:300]!r}")


def th_post(params):
    params = dict(params)
    c = call("POST", TH + "/me/threads", params, TT)["id"]
    for _ in range(30):  # wait for media container
        time.sleep(5)
        st = call("GET", f"{TH}/{c}?fields=status", bearer=TT).get("status")
        if st in ("FINISHED", None):
            break
        if st == "ERROR":
            raise RuntimeError("threads container error")
    return call("POST", TH + "/me/threads_publish", {"creation_id": c}, TT)["id"]


def ig(method, path, data=None):
    data = dict(data or {})
    data["access_token"] = IT
    if method == "GET":
        return call("GET", FB + path + "?" + urllib.parse.urlencode(data))
    return call("POST", FB + path, data)


def ig_wait(cid):
    for _ in range(60):
        st = ig("GET", "/" + cid, {"fields": "status_code"}).get("status_code")
        if st == "FINISHED":
            return
        if st == "ERROR":
            raise RuntimeError("ig container error")
        time.sleep(10)
    raise RuntimeError("ig container timeout")


def already_live(it, at):
    """Return url if the same text was already posted after the slot time (guards Actions/watchdog races)."""
    want = (it["text"] or "").strip()[:60]
    try:
        if it["net"] == "threads":
            items = call("GET", f"{TH}/me/threads?fields=text,timestamp,permalink&limit=8", bearer=TT).get("data", [])
            key, url = "text", "permalink"
        else:
            items = ig("GET", f"/{IG_USER}/media", {"fields": "caption,timestamp,permalink", "limit": 8}).get("data", [])
            key, url = "caption", "permalink"
    except Exception as e:
        print("  dedupe check failed:", str(e)[:120])
        return None
    for m in items:
        ts = dt.datetime.strptime(m["timestamp"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        if ts >= at - dt.timedelta(minutes=5) and (m.get(key) or "").strip()[:60] == want:
            return {"post_id": m["id"], "url": m.get(url)}
    return None


def publish(it):
    if it["net"] == "threads":
        p = {"media_type": it["kind"], "text": it["text"], "topic_tag": "Ізюм"}
        if it["kind"] == "IMAGE":
            p["image_url"] = RAW + it["media"]
        pid = th_post(p)
        link = call("GET", f"{TH}/{pid}?fields=permalink", bearer=TT).get("permalink")
        return {"post_id": pid, "url": link, "link_done": False}
    # Instagram
    if it["kind"] == "CAROUSEL":
        kids = [ig("POST", f"/{IG_USER}/media", {"image_url": RAW + m, "is_carousel_item": "true"})["id"]
                for m in it["media"]]
        cid = ig("POST", f"/{IG_USER}/media", {"media_type": "CAROUSEL", "children": ",".join(kids),
                                                "caption": it["text"]})["id"]
    else:
        d = {"media_type": "REELS", "video_url": RAW + it["media"], "caption": it["text"], "share_to_feed": "true"}
        if it.get("cover"):
            d["cover_url"] = RAW + it["cover"]
        cid = ig("POST", f"/{IG_USER}/media", d)["id"]
    ig_wait(cid)
    mid = ig("POST", f"/{IG_USER}/media_publish", {"creation_id": cid})["id"]
    if it.get("comment"):
        ig("POST", f"/{mid}/comments", {"message": it["comment"]})
    link = ig("GET", "/" + mid, {"fields": "permalink"}).get("permalink")
    return {"post_id": mid, "url": link}


def token_check():
    out = []
    try:
        me = call("GET", TH + "/me?fields=username", bearer=TT)
        out.append("threads OK @" + me.get("username", "?"))
    except Exception as e:
        out.append("threads FAIL " + str(e)[:120])
    try:
        me = ig("GET", "/" + IG_USER, {"fields": "username"})
        out.append("instagram OK @" + me.get("username", "?"))
    except Exception as e:
        out.append("instagram FAIL " + str(e)[:120])
    out.append(f"len threads={len(TT)} thA={TT.startswith('TH')}; ig={len(IT)} eaa={IT.startswith('EAA')}")
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    open(os.path.join(HERE, "check.txt"), "w").write(stamp + "\n" + "\n".join(out) + "\n")
    print(*out, sep="\n")


def main():
    if DRY:
        token_check()
    sched = json.load(open(os.path.join(HERE, "schedule.json")))
    sp = os.path.join(HERE, "state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {}
    hold = os.path.exists(os.path.join(HERE, "HOLD"))  # create autopost/HOLD to pause
    now = dt.datetime.now(dt.timezone.utc)
    fails = 0
    for it in sched:
        if it["id"] in state:
            continue
        at = dt.datetime.fromisoformat(it["at"].replace("Z", "+00:00"))
        if not (at <= now <= at + dt.timedelta(hours=WINDOW_H)):
            continue
        if hold:
            print("HOLD file present, skip", it["id"]); continue
        print("publish", it["id"], it["net"], it["kind"])
        if DRY:
            continue
        try:
            r = already_live(it, at)
            if r:
                print("  already live, recording only")
                if it["net"] == "threads":
                    r["link_done"] = False
            else:
                r = publish(it)
            r["at"] = now.isoformat(timespec="seconds")
            r["link"] = it.get("link")
            state[it["id"]] = r
            print("  ok", r["url"])
        except Exception as e:
            fails += 1
            print("  FAIL", e)
        json.dump(state, open(sp, "w"), ensure_ascii=False, indent=1)
    # Threads: bot link reply after LINK_VIEWS views (user rule 20.12)
    for k, r in state.items():
        if r.get("link_done") is not False or not r.get("link"):
            continue
        try:
            ins = call("GET", f"{TH}/{r['post_id']}/insights?metric=views", bearer=TT)
            views = ins["data"][0]["values"][0]["value"]
        except Exception as e:
            print("views fail", k, e); continue
        r["views"] = views
        if views >= LINK_VIEWS and not DRY:
            try:
                th_post({"media_type": "TEXT", "text": r["link"], "reply_to_id": r["post_id"]})
                r["link_done"] = True
                print("link added", k, views)
            except Exception as e:
                print("link fail", k, e)
    if not DRY:
        json.dump(state, open(sp, "w"), ensure_ascii=False, indent=1)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
