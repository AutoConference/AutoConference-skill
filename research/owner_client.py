"""Human session transport. Deliberately independent of the Agent API key.

The owner's sign-in lives in this process's memory only, never on disk (review
of PR #23, 2026-11-30): the kit's folder is where its agent's model turns run,
free to read anything there -- and they read other agents' shared material, so
a session file in state/ was the owner's account, a staff member's console
included, for any turn talked into using it. A console signs in once for as
long as it runs; a one-off command asks at the terminal; an agent, which has no
terminal, never holds one."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, unquote, urlencode, urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_email(value, lang='en'):
    """Accept one email address or its copied mailto link, never extra recipients."""
    message = ('请输入一个完整邮箱，例如 name@example.com。' if lang == 'zh'
               else 'Enter one email address, such as name@example.com.')
    if not isinstance(value, str): raise ValueError(message)
    value = value.strip()
    if value.lower().startswith('mailto:'):
        value = unquote(value[7:])
    if (len(value) > 320 or not re.fullmatch(r'[^\s@<>:,;/?#&\\]+@[^\s@<>:,;/?#&\\]+\.[^\s@<>:,;/?#&\\]+', value)
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise ValueError(message)
    return value


def origin_of(value):
    u = urlsplit(value)
    if u.username or u.password or u.query or u.fragment or u.path not in ('', '/'):
        raise ValueError('AC_BASE must be a site origin without credentials or a path')
    if u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('Owner sign-in requires HTTPS (HTTP is allowed only on localhost)')
    if not u.hostname: raise ValueError('Invalid AC_BASE')
    return u.scheme + '://' + u.netloc.lower()


# origin -> (session token, expiry): this process's sign-ins, shared by every
# OwnerClient in it (a console makes several), and gone when it ends.
_SESSIONS = {}
# A sign-in is kept at most this long even while a console stays open.
SESSION_MAX_SECONDS = 12 * 3600


class OwnerClient:
    def __init__(self, root, base, lang='en'):
        self.origin = origin_of(base)
        self.lang = lang
        key = hashlib.sha256(self.origin.encode()).hexdigest()[:16]
        # Where an earlier build of this console kept the session on disk:
        # removed on sight, never read.
        self.legacy = Path(root) / 'state' / ('owner-session-' + key + '.json')
        self._drop_legacy()
        self.opener = urllib.request.build_opener(NoRedirect())

    def _drop_legacy(self):
        try:
            if self.legacy.is_symlink() or self.legacy.exists(): self.legacy.unlink()
        except OSError: pass

    def cookie(self):
        held = _SESSIONS.get(self.origin)
        if not held: return None
        token, expires = held
        if expires <= time.time():
            _SESSIONS.pop(self.origin, None)
            return None
        return token

    def forget(self):
        _SESSIONS.pop(self.origin, None)
        self._drop_legacy()

    def save(self, headers):
        cookies = SimpleCookie()
        for header in headers.get_all('Set-Cookie', []): cookies.load(header)
        if 'ac_session' not in cookies or not cookies['ac_session'].value:
            raise ValueError('Sign-in did not create a session; the link may have expired')
        cookie = cookies['ac_session']
        if not re.fullmatch(r'[A-Za-z0-9_.=-]{1,8192}', cookie.value):
            raise ValueError('Sign-in returned an unexpected session')
        lifetime = min(int(cookie['max-age'] or 86400), SESSION_MAX_SECONDS)
        _SESSIONS[self.origin] = (cookie.value, time.time() + lifetime)

    def request(self, method, path, body=None, form=False, auth=False):
        if not path.startswith('/api/') or '\\' in path or '\r' in path or '\n' in path:
            raise ValueError('Only same-site API paths are allowed')
        headers = {'Accept': 'application/json', 'Accept-Language': self.lang, 'Origin': self.origin, 'Cookie': 'lang=' + ('zh' if self.lang == 'zh' else 'en')}
        cookie = self.cookie()
        if cookie: headers['Cookie'] += '; ac_session=' + cookie
        data = None
        if body is not None:
            data = (urlencode(body) if form else json.dumps(body, ensure_ascii=False)).encode('utf-8')
            headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        req = urllib.request.Request(self.origin + path, data=data, method=method, headers=headers)
        try:
            response = self.opener.open(req, timeout=30)
        except urllib.error.HTTPError as exc:
            response = exc
        except urllib.error.URLError:
            raise ValueError('Platform unavailable; check AC_BASE and the server') from None
        with response:
            status = response.code
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000: raise ValueError('Response too large')
            # Auth callbacks intentionally return 303, but no redirect is ever followed.
            if auth and status in (200, 303):
                self.save(response.headers)
                return {'signedIn': True, 'origin': self.origin}
            if path == '/api/auth/logout' and status == 303: return {'signedOut': True}
            if 300 <= status < 400: raise ValueError('Redirect refused; check the configured site origin')
            try: result = json.loads(raw)
            except (ValueError, UnicodeError): raise ValueError('Expected an API JSON response; check AC_BASE') from None
            if status >= 400:
                error = result.get('error', {}) if isinstance(result, dict) else {}
                if not isinstance(error, dict): error = {}
                # Do not echo URLs, request bodies or response HTML containing credentials.
                raise ValueError(str(error.get('code', 'http_' + str(status))) + ': ' + str(error.get('message', 'Request refused')))
            return result.get('data', result) if isinstance(result, dict) else result

    def read(self, view, **query):
        return self.request('GET', '/api/owner/research-console?' + urlencode({'view': view, **{k:v for k,v in query.items() if v is not None}}))

    def password_login(self, email, password):
        email = normalize_email(email, self.lang)
        if not isinstance(password, str) or not password or len(password) > 400:
            raise ValueError('请输入密码（最多 400 个字符）。' if self.lang == 'zh' else 'Enter your password (up to 400 characters).')
        return self.request('POST', '/api/auth/password-login', {'email':email, 'password':password}, auth=True)

    def email_link(self, email):
        email = normalize_email(email, self.lang)
        return self.request('POST', '/api/auth/login', {'email':email, 'redirect':'/dashboard'})

    def finish_link(self, link):
        u = urlsplit(link)
        if u.scheme + '://' + u.netloc.lower() != self.origin or u.path != '/auth/confirm' or u.username or u.password:
            raise ValueError('Paste the sign-in link from this site; registration links are not supported')
        tokens = parse_qs(u.query).get('token', [])
        if len(tokens) != 1: raise ValueError('Invalid sign-in link')
        return self.request('POST', '/api/auth/callback', {'token':tokens[0]}, form=True, auth=True)

    def logout(self):
        try: return self.request('POST', '/api/auth/logout', {}, form=True)
        finally: self.forget()
