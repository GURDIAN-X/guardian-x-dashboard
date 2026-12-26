"""Lola Watchdog: checks the Guardian-X web systems from outside and reports to the database.

Runs on GitHub's servers, so it keeps watching when the owner's PC is off and does not depend on
anything it watches. Uses only the PUBLIC anon key plus a private WATCHDOG_KEY secret that can do
exactly one thing: add check results (see supabase/watchdog.sql). Exits with an error when something
is down, so GitHub also emails the owner even if the database itself is the thing that is down.
Set DRY_RUN=1 to print the results without reporting.
"""
import hashlib, json, os, socket, ssl, sys, time, urllib.error, urllib.request

SUPABASE = 'https://djshmmpjrvymrjpumegj.supabase.co'
ANON = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImRqc2htbXBqcnZ5bXJqcHVtZWdqIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NTk0ODMwOTUsImV4cCI6MjA3NTA1OTA5NX0.gFlX4nSudLOhcupnzqLaDcPKX_pRgTKqnzeQFe3y7VQ'  # the public key that is already inside the website
SITE = 'https://www.guardianxdigital.com/'
DRY = os.environ.get('DRY_RUN') == '1'


def fetch(url, headers=None, timeout=20):
    started = time.time()
    request = urllib.request.Request(url, headers={'User-Agent': 'GuardianX-Watchdog/1', **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            hdrs = {k.lower(): v for k, v in reply.headers.items()}
            return reply.status, reply.read(), int((time.time() - started) * 1000), hdrs
    except urllib.error.HTTPError as error:
        return error.code, b'', int((time.time() - started) * 1000), {}
    except Exception:
        return 0, b'', int((time.time() - started) * 1000), {}


def result(target, ok, status=None, ms=None, note=''):
    return {'target': target, 'ok': bool(ok), 'status': status, 'ms': ms, 'note': note[:200]}


def page(target, url, must_contain, headers=None):
    status, body, ms, _ = fetch(url, headers)
    ok = status == 200 and must_contain.encode() in body
    note = '' if ok else ('HTTP %s' % status if status != 200 else 'expected text is missing')
    return result(target, ok, status, ms, note)


def security_headers_check(target, url):
    """24/7 check: ensures Cloudflare Pages 6/6 security headers stay active even when PC is off."""
    required = [
        'strict-transport-security',
        'content-security-policy',
        'x-frame-options',
        'x-content-type-options',
        'referrer-policy',
        'permissions-policy',
    ]
    status, _, ms, hdrs = fetch(url)
    missing = [h for h in required if h not in hdrs]
    ok = status == 200 and not missing
    note = '6/6 headers active' if ok else ('missing: ' + ', '.join(missing))
    return result(target, ok, status, ms, note)


def certificate(host):
    try:
        context = ssl.create_default_context()
        with socket.create_connection((host, 443), 10) as raw, context.wrap_socket(raw, server_hostname=host) as tls:
            days = int((ssl.cert_time_to_seconds(tls.getpeercert()['notAfter']) - time.time()) / 86400)
        return result('certificate', days >= 14, 200, None, '%d days left' % days)
    except Exception as error:
        return result('certificate', False, 0, None, 'cannot read certificate: %s' % type(error).__name__)


def integrity():
    """The live home page must be exactly the file in the repository (detects tampering)."""
    wanted = hashlib.sha256(open('index.html', 'rb').read()).hexdigest()
    for attempt in range(2):
        status, body, ms, _ = fetch(SITE + '?w=%d' % time.time())
        if status == 200 and hashlib.sha256(body).hexdigest() == wanted:
            return result('integrity', True, 200, ms, 'matches the repository')
        if attempt == 0 and not DRY:
            time.sleep(60)  # a deploy may be in progress
    return result('integrity', False, status, ms, 'live page differs from the repository')


results = [
    page('website', SITE, 'Guardian-X'),
    page('forge', 'https://forge.guardianxdigital.com/', 'Prompt Forge'),
    page('minutehub', 'https://minutehub.guardianxdigital.com/', 'MinuteHub'),
    page('magnet', 'https://magnet.guardianxdigital.com/', 'MagnetAI'),
    page('supabase', SUPABASE + '/auth/v1/health', 'GoTrue', {'apikey': ANON}),
    certificate('www.guardianxdigital.com'),
    security_headers_check('web_headers', SITE),
    security_headers_check('mh_headers', 'https://minutehub.guardianxdigital.com/'),
    integrity(),
]

for r in results:
    print('%-12s %-4s %-5s %-6s %s' % (r['target'], 'OK' if r['ok'] else 'DOWN', r['status'], r['ms'], r['note']))

if not DRY:
    key = os.environ.get('WATCHDOG_KEY', '')
    if not key:
        # Not switched on yet: still check and still raise the alarm, but do not treat it as a failure.
        print('WATCHDOG_KEY secret is not set: results are not saved to the database yet.')
    else:
        body = json.dumps({'p_key': key, 'p_results': results}).encode()
        request = urllib.request.Request(SUPABASE + '/rest/v1/rpc/watchdog_report', data=body, method='POST', headers={
            'apikey': ANON, 'Authorization': 'Bearer ' + ANON, 'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(request, timeout=30).read()
            print('reported', len(results), 'checks')
        except urllib.error.HTTPError as error:
            sys.exit('report refused: HTTP %s' % error.code)
        except Exception as error:
            sys.exit('report failed: %s' % type(error).__name__)

if not all(r['ok'] for r in results):
    sys.exit('Something needs attention: ' + ', '.join(r['target'] for r in results if not r['ok']))
