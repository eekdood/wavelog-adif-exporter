"""Read-only Wavelog ADIF export service. Python standard library only."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import signal
import tempfile
import threading
import time
from urllib import error, parse, request

LOG = logging.getLogger('exporter')
HEADER = 'Wavelog ADIF export\n<ADIF_VER:5>3.1.7\n<EOH>\n'


class ExportError(Exception):
    pass


def secret(name):
    value, filename = os.getenv(name, ''), os.getenv(name + '_FILE', '')
    if value and filename:
        raise ExportError(f'Use only {name} or {name}_FILE')
    value = Path(filename).read_text().strip() if filename else value.strip()
    if not value or '\n' in value or '\r' in value:
        raise ExportError(f'{name} is missing or invalid')
    return value


class Config:
    def __init__(self):
        self.directory = Path(os.getenv('EXPORT_DIR', '/exports'))
        self.filename = os.getenv('EXPORT_FILENAME', 'wavelog.adi')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*\.(adi|adif)', self.filename):
            raise ExportError('EXPORT_FILENAME must be a simple .adi or .adif filename')
        self.path = self.directory / self.filename
        self.max_age = int(os.getenv('EXPORT_MAX_AGE', '3600'))
        if self.max_age <= 0:
            raise ExportError('EXPORT_MAX_AGE must be positive seconds')

    def api(self):
        url = os.getenv('WAVELOG_URL', '').rstrip('/')
        parts = parse.urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
            raise ExportError('WAVELOG_URL must be an HTTP(S) base URL without credentials, query or fragment')
        stations = os.getenv('WAVELOG_STATION_IDS', '').strip()
        if stations and not re.fullmatch(r'[1-9][0-9]*(,[1-9][0-9]*)*', stations):
            raise ExportError('WAVELOG_STATION_IDS must be comma-separated positive integers')
        return url + '/api/v2/qso', secret('WAVELOG_API_TOKEN'), stations


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the bearer token to a redirect target.
        return None


def fetch(endpoint, token, stations, page):
    params = dict(format='adif', page=page, per_page=1000)
    if stations:
        params['station_id'] = stations
    req = request.Request(endpoint + '?' + parse.urlencode(params),
                          headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}, method='GET')
    try:
        with request.build_opener(NoRedirect()).open(req, timeout=60) as response:
            payload = response.read(64 * 1024 * 1024 + 1)
        if len(payload) > 64 * 1024 * 1024:
            raise ExportError('API page exceeds 64 MiB')
        return json.loads(payload)
    except error.HTTPError as exc:
        exc.close()
        raise ExportError(f'API HTTP {exc.code}; check URL, token scope and Wavelog logs') from None
    except (error.URLError, TimeoutError, OSError, ValueError):
        raise ExportError('API connection, timeout or JSON error') from None


def adif_page(text):
    """Validate length-delimited fields; tokens inside field values are data."""
    if not isinstance(text, str):
        raise ExportError('Missing ADIF document')
    pos = text.find('<')
    if pos < 0:
        raise ExportError('Missing ADIF header')
    header_end = None
    count = fields = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        end = text.find('>', pos)
        if text[pos] != '<' or end < 0:
            raise ExportError('Malformed ADIF tag or trailing data')
        tag = text[pos + 1:end].upper()
        pos = end + 1
        if tag == 'EOH':
            if header_end is not None or count:
                raise ExportError('Duplicate ADIF header')
            header_end, fields = pos, 0
        elif tag == 'EOR':
            if header_end is None or not fields:
                raise ExportError('Invalid ADIF record')
            count += 1
            fields = 0
        else:
            match = re.fullmatch(r'[A-Z][A-Z0-9_]*:([0-9]+)(?::[A-Z])?', tag)
            if not match:
                raise ExportError('Invalid ADIF field')
            pos += int(match[1])
            if pos > len(text):
                raise ExportError('Truncated ADIF field')
            fields += 1
    if header_end is None or fields:
        raise ExportError('Missing header or unterminated ADIF record')
    return text[:header_end] + '\n', text[header_end:].strip() + '\n', count


@contextmanager
def export_lock(config):
    with (config.directory / '.export.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ExportError('Another export is running') from None
        yield


def integer(obj, key):
    value = obj[key]
    if type(value) is not int or value < 0:
        raise ExportError('Invalid pagination counts')
    return value


def export(config):
    endpoint, token, stations = config.api()
    with export_lock(config):
        started = time.monotonic()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=config.directory,
                                             prefix='.export-', delete=False) as out:
                temporary = Path(out.name)
                page, total_count, expected_total = 1, 0, None
                while True:
                    payload = fetch(endpoint, token, stations, page)
                    try:
                        data, meta = payload['data'], payload['meta']
                        exported = integer(data, 'exported')
                        total = integer(meta, 'total')
                        if integer(meta, 'page') != page or integer(meta, 'count') != exported:
                            raise ExportError('Inconsistent page metadata')
                        if type(meta['has_more']) is not bool:
                            raise ExportError('Invalid has_more flag')
                        if expected_total is None:
                            expected_total = total
                        if total != expected_total:
                            raise ExportError('QSO total changed during export; retry next run')
                        if exported == 0 and data['adif'] is None:
                            header, body, count = HEADER, '', 0
                        else:
                            header, body, count = adif_page(data['adif'])
                        if count != exported or (meta['has_more'] and count == 0):
                            raise ExportError('ADIF record count mismatch or empty nonfinal page')
                        if page == 1:
                            out.write(header)
                        out.write(body)
                        total_count += count
                        LOG.info('Page %d: %d QSOs; accumulated %d/%d', page, count, total_count, total)
                        if not meta['has_more']:
                            break
                        page += 1
                        if page > 100000 or total_count >= total:
                            raise ExportError('Invalid pagination progress')
                    except (KeyError, TypeError, IndexError):
                        raise ExportError('Invalid API response envelope') from None
                if total_count != expected_total:
                    raise ExportError('Incomplete export: total count mismatch')
                out.flush()
                os.fchmod(out.fileno(), 0o644)
                os.fsync(out.fileno())
            os.replace(temporary, config.path)
            temporary = None
            LOG.info('Published %s: %d QSOs in %.1fs', config.filename, total_count, time.monotonic() - started)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def health(config):
    try:
        stat = config.path.stat()
        age = time.time() - stat.st_mtime
        if stat.st_size == 0 or age < -60 or age > config.max_age:
            raise ExportError('Export is empty, stale or has a future timestamp')
    except FileNotFoundError:
        raise ExportError('Export is missing') from None
    LOG.info('Export healthy; age %.0fs', age)


class Cron:
    """Numeric five-field UTC cron: lists, ranges and steps; cron DOM/DOW OR."""
    def __init__(self, expression):
        parts = expression.split()
        if len(parts) != 5:
            raise ExportError('EXPORT_SCHEDULE requires five numeric cron fields')
        self.wild = [p.startswith('*') for p in parts]
        self.fields = []
        try:
            for field, low, high in zip(parts, (0, 0, 1, 1, 0), (59, 23, 31, 12, 7)):
                values = set()
                for item in field.split(','):
                    base, *step_parts = item.split('/')
                    step = int(step_parts[0]) if step_parts else 1
                    if len(step_parts) > 1 or step <= 0:
                        raise ValueError
                    if base == '*':
                        start, stop = low, high
                    elif '-' in base:
                        start, stop = map(int, base.split('-'))
                    else:
                        start = int(base)
                        stop = high if step_parts else start
                    if not low <= start <= stop <= high:
                        raise ValueError
                    values.update(range(start, stop + 1, step))
                self.fields.append(values)
            if 7 in self.fields[4]:
                self.fields[4].add(0)
        except ValueError:
            raise ExportError('Invalid numeric cron expression') from None

    def matches(self, now):
        minute, hour, dom, month, dow = self.fields
        a, b = now.day in dom, (now.weekday() + 1) % 7 in dow
        day = (a and b) if self.wild[2] or self.wild[4] else (a or b)
        return now.minute in minute and now.hour in hour and now.month in month and day


def daemon(config):
    cron = Cron(os.getenv('EXPORT_SCHEDULE', '*/15 * * * *'))
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    def run():
        try:
            export(config)
        except ExportError as exc:
            LOG.error('Export failed; previous file retained: %s', exc)
        except (OSError, ValueError):
            # Arbitrary exception text can contain configuration or secrets.
            LOG.error('Export failed; previous file retained. Check configuration and volume permissions.')
    last_minute = int(time.time() // 60)
    run()
    while not stop.wait(1):
        minute = int(time.time() // 60)
        if minute != last_minute:
            last_minute = minute
            if cron.matches(datetime.now(timezone.utc)):
                run()


def main():
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(level=logging.INFO, format='%(asctime)sZ %(levelname)s %(message)s', datefmt='%Y-%m-%dT%H:%M:%S')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('daemon', 'once', 'health'), nargs='?', default='daemon')
    args = parser.parse_args()
    try:
        config = Config()
        if args.command == 'health':
            health(config)
        elif args.command == 'once':
            export(config)
        else:
            daemon(config)
        return 0
    except ExportError as exc:
        LOG.error('%s', exc)
    except (OSError, ValueError):
        LOG.error('Configuration or filesystem error; check settings and permissions')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
