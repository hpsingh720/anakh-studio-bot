#!/usr/bin/env python3
"""Anakh Studio bot.

Runs on GitHub Actions, started every few minutes. Each run it:
  1. reads new Telegram messages and button taps,
  2. sends this week's design ideas on Sunday,
  3. posts one due design to Instagram.
While you're using it, a run stays awake for a few minutes and answers in seconds.
Everything it remembers lives in state.json.
All files sit at the top of the repo (no folders), except the workflow file.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid

import media

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT  # brand.json, ideas.json, state.json live next to bot.py
DESIGNS = ROOT / 'designs'
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def env(k, default=''):
    return (os.environ.get(k) or default).strip()


TOKEN = env('TELEGRAM_BOT_TOKEN')
PASSWORD = env('BOT_PASSWORD')
IG_USER = env('IG_USER_ID')
IG_TOKEN = env('IG_ACCESS_TOKEN')
# Instagram-login tokens start with IGAA and use graph.instagram.com;
# Facebook-login tokens start with EAA and use graph.facebook.com.
IG_HOST = env('IG_API_HOST') or ('graph.facebook.com' if IG_TOKEN.startswith('EAA') else 'graph.instagram.com')
IG_V = env('IG_API_VERSION', 'v25.0')
REPO = env('GITHUB_REPOSITORY')
BRANCH = env('GITHUB_REF_NAME', 'main')
IN_ACTIONS = env('GITHUB_ACTIONS') == 'true'

# Staying awake: after you send a message or tap a button, the run keeps listening
# so the next reply comes in seconds. GitHub stops a run at 10 minutes, so it ends well before.
STAY_AWAKE = IN_ACTIONS
AWAKE_AFTER_MSG = 5 * 60   # keep listening this long after your last message or tap
AWAKE_MAX = 6 * 60         # never run longer than this
POLL = 20                  # seconds Telegram waits for a new message in one call


class ApiError(Exception):
    pass


# ---------------------------------------------------------------- http

def _request(url, data=None, headers=None, timeout=120):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise ApiError(f'HTTP {e.code}: {e.read().decode("utf-8", "replace")[:500]}') from None


def _multipart(fields, files):
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (name, data, mime) in files.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                f'Content-Type: {mime}\r\n\r\n').encode() + data + b'\r\n'
    out += f'--{boundary}--\r\n'.encode()
    return bytes(out), f'multipart/form-data; boundary={boundary}'


def tg(method, files=None, **params):
    """Call the Telegram Bot API."""
    url = f'https://api.telegram.org/bot{TOKEN}/{method}'
    if files:
        fields = {k: json.dumps(v) if isinstance(v, (dict, list)) else str(v) for k, v in params.items()}
        body, ctype = _multipart(fields, files)
        raw = _request(url, body, {'Content-Type': ctype})
    else:
        raw = _request(url, json.dumps(params).encode(), {'Content-Type': 'application/json'})
    res = json.loads(raw)
    if not res.get('ok'):
        raise ApiError(res.get('description', 'Telegram error'))
    return res['result']


def tg_download(file_id):
    f = tg('getFile', file_id=file_id)
    return _request(f'https://api.telegram.org/file/bot{TOKEN}/{f["file_path"]}')


def ig(method, path, **params):
    """Call the Instagram API."""
    url = f'https://{IG_HOST}/{IG_V}/{path}'
    params['access_token'] = IG_TOKEN
    q = urllib.parse.urlencode(params)
    try:
        raw = _request(f'{url}?{q}') if method == 'GET' else _request(url, q.encode())
    except ApiError as e:
        raise ApiError(f'Instagram: {e}') from None
    res = json.loads(raw)
    if isinstance(res, dict) and res.get('error'):
        raise ApiError(f"Instagram: {res['error'].get('message')}")
    return res


# ---------------------------------------------------------------- git

def git(*args):
    return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True)


def git_pull():
    """Start from the newest saved state. A run can be queued before the last one saved."""
    if IN_ACTIONS:
        r = git('pull', '--rebase', '-q')
        if r.returncode:
            print('git pull:', r.stderr.strip())


def git_save():
    """Save state and new designs to GitHub now, so Instagram can fetch the images."""
    if not IN_ACTIONS:
        return
    git('add', '-A')
    if git('diff', '--cached', '--quiet').returncode == 0:
        return
    git('-c', 'user.name=anakh-bot', '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
        'commit', '-qm', 'bot: update')
    for _ in range(3):
        if git('push', '-q').returncode == 0:
            return
        git('pull', '--rebase', '-q')
    print('git push failed')


# ---------------------------------------------------------------- state

def load(name, default):
    p = DATA / name
    return json.loads(p.read_text()) if p.exists() else default


def save(name, obj):
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')


def now():
    return dt.datetime.now(IST)


def week_id(t):
    # weeks start on Sunday here, so Sunday's batch counts for the coming week
    y, w, _ = (t + dt.timedelta(days=1)).isocalendar()
    return f'{y}-W{w:02d}'


def esc(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def nice_time(iso):
    t = dt.datetime.fromisoformat(iso).astimezone(IST)
    return f"{DAYS[t.weekday()]} {t.day} {t.strftime('%b')}, {t.strftime('%I:%M %p').lstrip('0')}"


# ---------------------------------------------------------------- the bot

class Bot:
    def __init__(self):
        self.ideas = load('ideas.json', [])
        self.by_id = {i['id']: i for i in self.ideas}
        self.brand = load('brand.json', {})
        self.st = load('state.json', {})
        self.st.setdefault('offset', 0)
        self.st.setdefault('owner', None)
        self.st.setdefault('ideas', {})
        self.st.setdefault('lastWeekly', '')
        self.st.setdefault('notes', {})
        for i in self.ideas:
            if i.get('made'):
                self.st['ideas'].setdefault(i['id'], {'status': 'made'})

    # ---- helpers
    def info(self, id):
        return self.st['ideas'].setdefault(id, {'status': 'new'})

    def say(self, text, **kw):
        if not self.st['owner']:
            return None
        return tg('sendMessage', chat_id=self.st['owner'], text=text, parse_mode='HTML',
                  disable_web_page_preview=True, **kw)

    def note_once(self, key, text):
        """Send a warning at most once a day."""
        today = now().date().isoformat()
        if self.st['notes'].get(key) != today:
            self.st['notes'][key] = today
            self.say(text)

    def caption(self, idea):
        tags = []
        for t in self.brand.get('hashtags', []) + idea.get('tags', []):
            if t not in tags:
                tags.append(t)
        kw = self.brand.get('orderKeyword', 'ORDER')
        return (f"{idea['caption']}\n\n{idea['product']} · heavyweight cotton · printed to order.\n"
                f"Comment \"{kw}\" and we'll DM you the details.\n\n" + ' '.join('#' + t for t in tags[:10]))

    def next_slot(self):
        taken = {v['slot'] for v in self.st['ideas'].values() if v.get('status') == 'approved' and v.get('slot')}
        days = [DAYS.index(d) for d in self.brand.get('postDays', ['Tue', 'Thu', 'Sat'])]
        until = self.brand.get('dailyUntil', '')
        hh, mm = map(int, self.brand.get('postTime', '19:30').split(':'))
        t0 = now()
        for add in range(0, 60):
            day = (t0 + dt.timedelta(days=add)).date()
            daily = bool(until) and day.isoformat() <= until
            if day.weekday() not in days and not daily:
                continue
            slot = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST)
            if slot <= t0 + dt.timedelta(minutes=10) or slot.isoformat() in taken:
                continue
            return slot.isoformat()
        return (t0 + dt.timedelta(days=1)).isoformat()

    # ---- ideas
    def send_ideas(self, count=None):
        count = count or self.brand.get('ideasPerWeek', 3)
        fresh = [i for i in self.ideas if self.info(i['id'])['status'] == 'new']
        if not fresh:
            self.say('The idea list is empty. Ask Claude to add more ideas to <code>ideas.json</code>.')
            return 0
        batch = fresh[:count]
        self.say(f"<b>This week's designs ({len(batch)})</b>\n\nFor each one: paste the 2 prompts into the Gemini app, "
                 'then reply to that idea with both images. I\'ll do the rest.')
        for n, idea in enumerate(batch, 1):
            text = (f"<b>Idea {n}/{len(batch)} — {esc(idea['name'])}</b>\n\n"
                    "<b>1.</b> Open Gemini, paste this (tap to copy):\n"
                    f"<code>{esc(idea['art_prompt'])}</code>\n\n"
                    "<b>2.</b> In the same Gemini chat, paste this:\n"
                    f"<code>{esc(idea['photo_prompt'])}</code>\n\n"
                    "<b>3.</b> Reply to this message with both images (artwork + photo).")
            msg = self.say(text)
            st = self.info(idea['id'])
            st.update(status='sent', msg=msg['message_id'] if msg else None, sentAt=now().isoformat())
        if len(fresh) - len(batch) < 6:
            self.say(f"Heads up: only {len(fresh) - len(batch)} ideas left in the list. Ask Claude for more.")
        return len(batch)

    def waiting_idea(self, reply_to):
        if reply_to:
            for id, v in self.st['ideas'].items():
                if v.get('msg') == reply_to and v.get('status') in ('sent', 'ready'):
                    return id
        pending = [(v.get('sentAt', ''), id) for id, v in self.st['ideas'].items() if v.get('status') == 'sent']
        return sorted(pending)[-1][1] if pending else None

    # ---- incoming images
    def on_image(self, msg):
        file_id = None
        if msg.get('photo'):
            file_id = msg['photo'][-1]['file_id']
        elif (msg.get('document') or {}).get('mime_type', '').startswith('image/'):
            file_id = msg['document']['file_id']
        if not file_id:
            return
        reply_to = (msg.get('reply_to_message') or {}).get('message_id')
        id = self.waiting_idea(reply_to)
        if not id:
            self.say("I'm not waiting for any images right now. Send /ideas to get new designs.")
            return
        idea, st = self.by_id[id], self.info(id)
        im = media.open_image(tg_download(file_id))
        cap = (msg.get('caption') or '').lower()
        if 'art' in cap:
            kind = 'art'
        elif 'photo' in cap:
            kind = 'photo'
        else:
            kind = 'art' if media.is_artwork(im) else 'photo'
            if st.get(kind) and not st.get('photo' if kind == 'art' else 'art'):
                kind = 'photo' if kind == 'art' else 'art'
        self.store(id, im, kind)
        if st.get('art') and st.get('photo'):
            self.preview(id)
        else:
            missing = 'photo (the model wearing it)' if st.get('art') else 'artwork (white background)'
            self.say(f"Got the {'artwork' if kind == 'art' else 'photo'} for <b>{esc(idea['name'])}</b>. Now send the {missing}.")

    def store(self, id, im, kind):
        idea, st = self.by_id[id], self.info(id)
        folder = DESIGNS / id
        if kind == 'art':
            media.to_jpeg(im, folder / 'art.jpg', quality=95)
            slide = media.artwork_slide(im, idea['name'], idea['product'])
            media.to_jpeg(slide, folder / 'slide.jpg', quality=92)
            st['art'] = f'designs/{id}/art.jpg'
            st['slide'] = f'designs/{id}/slide.jpg'
        else:
            media.to_jpeg(im, folder / 'photo.jpg', size=(1080, 1350), quality=92)
            st['photo'] = f'designs/{id}/photo.jpg'

    def import_launch(self):
        """Designs made before the bot: launch-<id>-art.jpg and launch-<id>-photo.jpg at the top of the repo.
        Each one is turned into a post and sent for Yes/No, then the dropped files are removed."""
        if not self.st['owner']:
            return
        for idea in self.ideas:
            id = idea['id']
            art, photo = ROOT / f'launch-{id}-art.jpg', ROOT / f'launch-{id}-photo.jpg'
            if not (art.exists() and photo.exists()):
                continue
            if self.info(id).get('status') in ('made', 'new', 'sent'):
                self.store(id, media.open_image(art.read_bytes()), 'art')
                self.store(id, media.open_image(photo.read_bytes()), 'photo')
                self.preview(id)
            art.unlink()
            photo.unlink()

    def move_up(self):
        """During launch, close gaps: approved posts move to the earliest free days (never later)."""
        if not self.launching():
            return
        q = sorted((v['slot'], id) for id, v in self.st['ideas'].items() if v.get('status') == 'approved' and v.get('slot'))
        if not q:
            return
        posted_days = {v['postedAt'][:10] for v in self.st['ideas'].values() if v.get('status') == 'posted' and v.get('postedAt')}
        hh, mm = map(int, self.brand.get('postTime', '19:30').split(':'))
        t0, free = now(), []
        for add in range(0, 60):
            day = (t0 + dt.timedelta(days=add)).date()
            slot = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST)
            if slot > t0 + dt.timedelta(minutes=10) and day.isoformat() not in posted_days:
                free.append(slot.isoformat())
            if len(free) == len(q):
                break
        moved = []
        for (old, id), new in zip(q, free):
            if new < old and (dt.datetime.fromisoformat(new) <= dt.datetime.fromisoformat(self.brand.get('dailyUntil') + 'T23:59:59+05:30')):
                self.info(id)['slot'] = new
                moved.append(f"• {esc(self.by_id[id]['name'])} — {nice_time(new)}")
        if moved:
            self.say('📅 <b>Moved up</b> (one post a day during launch):\n' + '\n'.join(moved))

    def launching(self):
        """True during the launch weeks, when the page posts every day."""
        until = self.brand.get('dailyUntil', '')
        return bool(until) and now().date().isoformat() <= until

    def preview(self, id):
        idea, st = self.by_id[id], self.info(id)
        files = {'p': ('photo.jpg', (ROOT / st['photo']).read_bytes(), 'image/jpeg'),
                 's': ('slide.jpg', (ROOT / st['slide']).read_bytes(), 'image/jpeg')}
        tg('sendMediaGroup', files=files, chat_id=self.st['owner'],
           media=[{'type': 'photo', 'media': 'attach://p'}, {'type': 'photo', 'media': 'attach://s'}])
        kb = {'inline_keyboard': [[{'text': '✅ Yes, post it', 'callback_data': f'y:{id}'},
                                   {'text': '❌ No', 'callback_data': f'n:{id}'}],
                                  [{'text': '🔁 Redo images', 'callback_data': f'r:{id}'}]]}
        self.say(f"<b>Post this?</b>\n\n{esc(self.caption(idea))}", reply_markup=kb)
        st['status'] = 'ready'

    # ---- buttons
    def on_button(self, cb):
        action, _, id = (cb.get('data') or '').partition(':')
        msg = cb.get('message') or {}
        try:
            # Telegram only takes this answer within seconds of the tap.
            # A tap read later is still handled; we just skip the answer.
            tg('answerCallbackQuery', callback_query_id=cb['id'])
        except ApiError:
            pass
        if id not in self.by_id:
            return
        st, name = self.info(id), esc(self.by_id[id]['name'])
        try:
            tg('editMessageReplyMarkup', chat_id=msg['chat']['id'], message_id=msg['message_id'],
               reply_markup={'inline_keyboard': []})
        except Exception:
            pass
        if st.get('status') != 'ready':
            self.say(f'<b>{name}</b> is already {st.get("status")}.')
            return
        if action == 'y':
            st.update(status='approved', slot=self.next_slot(), approvedAt=now().isoformat())
            self.say(f"✅ <b>{name}</b> will post on <b>{nice_time(st['slot'])}</b>.")
        elif action == 'n':
            st['status'] = 'skipped'
            self.say(f'❌ Skipped <b>{name}</b>.')
        elif action == 'r':
            for k in ('art', 'photo', 'slide'):
                st.pop(k, None)
            st['status'] = 'sent'
            self.say(f'🔁 OK. Reply to the <b>{name}</b> idea message with the new images.')

    # ---- commands
    def on_text(self, msg):
        text = (msg.get('text') or '').strip()
        cmd = text.split()[0].lower().split('@')[0] if text else ''
        if cmd == '/ideas':
            self.send_ideas()
            self.st['lastWeekly'] = week_id(now())
        elif cmd == '/queue':
            q = sorted((v['slot'], id) for id, v in self.st['ideas'].items() if v.get('status') == 'approved')
            lines = [f"• {esc(self.by_id[id]['name'])} — {nice_time(s)}" for s, id in q] or ['Nothing scheduled.']
            self.say('<b>Coming up</b>\n' + '\n'.join(lines))
        elif cmd == '/reel':
            self.make_reel()
        elif cmd == '/now':
            q = sorted((v['slot'], id) for id, v in self.st['ideas'].items() if v.get('status') == 'approved')
            if not q:
                self.say('Nothing is waiting to post. Tap Yes on a design first.')
                return
            id = q[0][1]
            self.info(id)['slot'] = now().isoformat()
            self.say(f"🚀 Posting <b>{esc(self.by_id[id]['name'])}</b> now…")
            git_save()  # make sure its images are on GitHub first
            self.post_due()
        else:
            self.say('<b>Commands</b>\n/ideas — get new designs now\n/queue — see what\'s scheduled\n'
                     '/now — post the next design right now\n'
                     '/reel — make a reel from your latest designs\n\nNew ideas also arrive every Sunday morning.')

    def reel_picks(self):
        """The latest 4 approved or posted designs, oldest first."""
        done = sorted(((v.get('approvedAt', ''), id) for id, v in self.st['ideas'].items()
                       if v.get('status') in ('approved', 'posted') and v.get('photo')), reverse=True)[:4]
        return [id for _, id in reversed(done)]

    def make_reel(self, auto=False):
        picks = self.reel_picks()
        if not picks:
            self.say('No approved designs yet. Approve a few first, then send /reel.')
            return
        if not auto:
            self.say('Making your reel… (about a minute)')
        out = pathlib.Path(tempfile.gettempdir()) / 'anakh-reel.mp4'
        media.build_reel([ROOT / self.st['ideas'][id]['photo'] for id in picks], out)
        names = ', '.join(self.by_id[id]['name'] for id in picks)
        head = "🎬 Today's reel" if auto else 'Reel'
        tg('sendVideo', files={'video': ('anakh-reel.mp4', out.read_bytes(), 'video/mp4')},
           chat_id=self.st['owner'], supports_streaming=True,
           caption=f'{head}: {names}.\nSave it, add a trending song in Instagram, and post it as a Reel.')
        out.unlink(missing_ok=True)
        self.st['lastReelSet'] = picks

    def auto_reel(self):
        """On reel days (Wed and Sun) in the evening, send a ready reel. You only add a song and post."""
        t = now()
        days = [DAYS.index(d) for d in self.brand.get('reelDays', [])]
        if not self.st['owner'] or t.weekday() not in days:
            return
        hh, mm = map(int, self.brand.get('reelTime', '18:00').split(':'))
        today = t.date().isoformat()
        if (t.hour, t.minute) < (hh, mm) or self.st.get('lastReel') == today:
            return
        self.st['lastReel'] = today
        picks = self.reel_picks()
        if len(picks) < 2 or picks == self.st.get('lastReelSet'):
            return  # not enough designs yet, or nothing new since the last reel
        self.make_reel(auto=True)

    # ---- updates loop
    def handle_updates(self, wait=0):
        updates = tg('getUpdates', offset=self.st['offset'], timeout=wait,
                     allowed_updates=['message', 'callback_query'])
        for u in updates:
            self.st['offset'] = u['update_id'] + 1
            try:
                self.handle(u)
            except Exception as e:
                traceback.print_exc()
                try:
                    self.say(f'⚠️ Something went wrong: <code>{esc(str(e)[:300])}</code>')
                except Exception:
                    pass
        return len(updates)

    def handle(self, u):
        if 'callback_query' in u:
            cb = u['callback_query']
            if cb['from']['id'] == self.st['owner']:
                self.on_button(cb)
            return
        msg = u.get('message')
        if not msg:
            return
        chat = msg['chat']['id']
        text = (msg.get('text') or '').strip()
        if text.startswith('/start'):
            given = text[len('/start'):].strip()
            if self.st['owner'] in (None, chat) and PASSWORD and given == PASSWORD:
                first = self.st['owner'] is None
                self.st['owner'] = chat
                self.say('👋 <b>Anakh Studio bot is connected.</b>\n\nYou\'ll get 3 design ideas every Sunday. '
                         'Paste the prompts into Gemini, reply with the images, then tap Yes or No.')
                if first:
                    self.send_ideas()
                    self.st['lastWeekly'] = week_id(now())
            else:
                tg('sendMessage', chat_id=chat, text='This is a private bot.')
            return
        if chat != self.st['owner']:
            return
        if msg.get('photo') or msg.get('document'):
            self.on_image(msg)
        elif text:
            self.on_text(msg)

    # ---- weekly ideas
    def weekly(self):
        t = now()
        if not self.st['owner'] or t.weekday() != 6 or t.hour < 10:
            return
        if self.st['lastWeekly'] == week_id(t):
            return
        self.st['lastWeekly'] = week_id(t)
        waiting = [id for id, v in self.st['ideas'].items() if v.get('status') in ('sent', 'ready')]
        if len(waiting) >= 3 and not self.launching():
            names = ', '.join(self.by_id[id]['name'] for id in waiting)
            self.say(f'Sunday reminder: these designs are still waiting for you: <b>{esc(names)}</b>.')
            return
        self.send_ideas()

    # ---- posting
    def post_due(self):
        due = sorted((v['slot'], id) for id, v in self.st['ideas'].items()
                     if v.get('status') == 'approved' and v.get('slot') and dt.datetime.fromisoformat(v['slot']) <= now())
        if not due:
            return
        if not (IG_USER and IG_TOKEN and REPO):
            self.note_once('ig', '⚠️ A post is due, but Instagram isn\'t connected yet. Add the IG_USER_ID and IG_ACCESS_TOKEN secrets.')
            return
        id = due[0][1]
        st, idea = self.info(id), self.by_id[id]
        try:
            mid, link = self.publish(id)
            st.update(status='posted', mediaId=mid, permalink=link, postedAt=now().isoformat())
            st.pop('error', None)
            self.say(f"📸 Posted <b>{esc(idea['name'])}</b>. {link or ''}\nWant a reel? Send /reel.")
        except Exception as e:
            st['attempts'] = st.get('attempts', 0) + 1
            st['error'] = str(e)[:300]
            hint = ' Your Instagram token may have expired: make a new one and update IG_ACCESS_TOKEN.' \
                if any(w in str(e).lower() for w in ('token', 'session', 'oauth')) else ''
            if st['attempts'] >= 3:
                st['status'] = 'failed'
                self.say(f"❌ Couldn't post <b>{esc(idea['name'])}</b> after 3 tries: <code>{esc(str(e)[:200])}</code>.{hint}")
            else:
                self.say(f"⚠️ Posting <b>{esc(idea['name'])}</b> failed, I'll retry in a few minutes: "
                         f"<code>{esc(str(e)[:200])}</code>.{hint}")

    def publish(self, id):
        st, idea = self.info(id), self.by_id[id]
        raw = f'https://raw.githubusercontent.com/{REPO}/{BRANCH}/'
        children = []
        for key in ('photo', 'slide'):
            c = ig('POST', f'{IG_USER}/media', image_url=raw + st[key], is_carousel_item='true')
            children.append(c['id'])
        params = dict(media_type='CAROUSEL', children=','.join(children), caption=self.caption(idea))
        if self.brand.get('aiLabel', True):
            try:
                parent = ig('POST', f'{IG_USER}/media', is_ai_generated='true', **params)
            except ApiError as e:
                if 'is_ai_generated' not in str(e):
                    raise
                parent = ig('POST', f'{IG_USER}/media', **params)
        else:
            parent = ig('POST', f'{IG_USER}/media', **params)
        for _ in range(30):
            s = ig('GET', parent['id'], fields='status_code').get('status_code')
            if s in (None, 'FINISHED'):
                break
            if s in ('ERROR', 'EXPIRED'):
                raise ApiError(f'Instagram could not process the images ({s}).')
            time.sleep(4)
        pub = ig('POST', f'{IG_USER}/media_publish', creation_id=parent['id'])
        link = ''
        try:
            link = ig('GET', pub['id'], fields='permalink').get('permalink', '')
        except Exception:
            pass
        return pub['id'], link

    def run(self):
        if not TOKEN:
            raise SystemExit('TELEGRAM_BOT_TOKEN is missing.')
        start, last_msg, rounds = time.time(), None, 0
        try:
            while True:
                got = self.safely(self.handle_updates, POLL if rounds else 0) or 0
                if got:
                    last_msg = time.time()
                if rounds == 0:
                    self.safely(self.import_launch)
                    self.safely(self.weekly)
                    self.safely(self.post_due)
                    self.safely(self.move_up)
                    self.safely(self.auto_reel)
                save('state.json', self.st)
                self.safely(git_save)
                rounds += 1
                if not STAY_AWAKE:
                    break
                t = time.time()
                if t - start > AWAKE_MAX:
                    break
                if last_msg is None and rounds >= 2:
                    break  # nobody around: listened once, stop
                if last_msg is not None and t - last_msg > AWAKE_AFTER_MSG:
                    break
        finally:
            save('state.json', self.st)

    @staticmethod
    def safely(step, *args):
        # a network hiccup shouldn't stop the run; the next round or run tries again
        try:
            return step(*args)
        except Exception:
            traceback.print_exc()


if __name__ == '__main__':
    git_pull()
    Bot().run()
