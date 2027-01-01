"""Bounded HTTPS transport shared by the document and browser-requested resources."""

MIB = 1024 * 1024
HTML_LIMIT = 10 * MIB
HTML_MAX = 16 * MIB
ASSET_LIMIT = 4 * MIB
ASSET_BUDGET = 20 * MIB
ASSET_COUNT = 160
MEDIA_TYPES = {
    'html': {'text/html'},
    'robots': {'text/plain'},
    'css': {'text/css'},
    'js': {'application/javascript', 'text/javascript', 'application/ecmascript',
           'text/ecmascript', 'application/x-javascript'},
    'image': {'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/svg+xml',
              'image/avif', 'image/bmp', 'image/x-icon'},
    'font': {'font/woff', 'font/woff2', 'font/ttf', 'font/otf', 'application/font-woff',
             'application/x-font-ttf', 'application/vnd.ms-fontobject'},
}


def html_limit_message(limit):
    return (f'HTML exceeds {limit // MIB} MiB; --max-html-mib accepts 1-16 '
            '(default 10 MiB)')


class _SnapshotError(ValueError):
    """Only fixed, non-sensitive messages may cross the CLI boundary."""


class _SnapshotBlocked(_SnapshotError):
    """Distinguish a denied asset or redirect from an unavailable one."""


def _snapshot_url(value, base=None):
    import re
    from urllib.parse import urljoin, urlsplit

    # Check raw input before urllib can strip controls or normalize an authority.
    if (not value or len(value) > 4096 or not re.fullmatch(r'[!-~]+', value)
            or '\\' in value or value.startswith('///')
            or re.search(r'%(?:[01]|7f|5c|(?![0-9a-f]{2}))', value, re.I)):
        raise _SnapshotBlocked('invalid snapshot URL')
    if base is None:
        if not value.lower().startswith('https://'):
            value = 'https://' + value
    elif not urlsplit(value).scheme:
        value = urljoin(base, value)
    parts = urlsplit(value)
    host = parts.hostname or ''
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    if (len(value) > 4096 or parts.scheme != 'https' or parts.netloc.lower() not in (host, host + ':443')
            or len(host) > 253 or not re.fullmatch(rf'(?:{label}\.)+[a-z]{{2,63}}', host)
            or host.endswith(('.local', '.localhost', '.internal', '.lan', '.home', '.arpa', '.onion'))):
        raise _SnapshotBlocked('expected a public HTTPS hostname on port 443')
    return parts


def _snapshot_address(host, remaining):
    import ipaddress
    import queue
    import socket
    import threading

    # getaddrinfo ignores socket timeouts. A late resolver can never open a socket.
    result = queue.Queue()

    def resolve():
        try:
            answers = socket.getaddrinfo(host + '.', 443, socket.AF_INET, socket.SOCK_STREAM)
        except Exception:
            answers = []
        result.put(answers)

    timeout = remaining()
    threading.Thread(target=resolve, daemon=True).start()
    answers = result.get(timeout=timeout)
    if not answers:
        raise _SnapshotError('could not resolve snapshot host')
    addresses = [ipaddress.IPv4Address(answer[4][0]) for answer in answers]
    # Python 3.9's is_global includes multicast and parts of special-use prefixes.
    # Azure also routes its platform virtual IP internally.
    for ip in addresses:
        if (not ip.is_global or ip.is_multicast or
                str(ip).startswith(('192.0.0.', '192.88.99.')) or str(ip) == '168.63.129.16'):
            raise _SnapshotBlocked('snapshot host is not public')
    return str(addresses[0])


def _gunzip(data, limit):
    """Inflate one gzip member, never past the limit for the plain body."""
    import zlib
    stream = zlib.decompressobj(31)
    try:
        body = stream.decompress(data, limit + 1)
    except zlib.error:
        raise _SnapshotError('invalid compressed response') from None
    if len(body) <= limit and (not stream.eof or stream.unused_data):
        raise _SnapshotError('invalid compressed response')
    return body


def _snapshot_body(response, limit, kind, consume=None):
    headers = response.headers
    if kind == 'robots' and response.status in (404, 410):
        return b''
    if response.status != 200:
        raise _SnapshotError(f'the site returned HTTP {response.status}')
    if (len(headers.get_all('Content-Type', [])) != 1
            or headers.get_content_type() not in MEDIA_TYPES[kind]):
        raise _SnapshotError('expected an HTML document' if kind == 'html' else 'unexpected asset type')
    encoding = response.getheader('Content-Encoding', 'identity').lower()
    if encoding not in ('identity', 'gzip'):
        raise _SnapshotError('unsupported response compression')
    length = response.getheader('Content-Length')
    transfer = response.getheader('Transfer-Encoding')
    if (headers.defects or (transfer is not None and
            (not response.chunked or transfer.lower() != 'chunked' or length is not None))):
        raise _SnapshotError('invalid snapshot response')
    if length is not None and (not length.isdigit() or len(length) > 10):
        raise _SnapshotError('invalid response length')
    too_large = html_limit_message(limit) if kind == 'html' else 'asset exceeds size limit'
    if length is not None and int(length) > limit:
        raise _SnapshotError(too_large)
    data = response.read(limit + 1)
    if len(data) > limit:
        raise _SnapshotError(too_large)
    if (not data and kind != 'robots') or (length is not None and len(data) != int(length)):
        raise _SnapshotError('empty or incomplete response')
    if encoding == 'gzip' and data:
        size = len(data)
        data = _gunzip(data, limit)
        if len(data) > limit:
            raise _SnapshotError(too_large)
        if not data and kind != 'robots':
            raise _SnapshotError('empty or incomplete response')
        # The VM receives the plain body. Charge its size, not the wire size.
        if consume and len(data) > size:
            consume(len(data) - size)
    return data


class SnapshotHosts:
    """Hostname matching only. URL, DNS and TLS checks apply in every mode."""

    def __init__(self, exact, suffixes, all_hosts):
        self.exact = frozenset(exact)
        self.suffixes = tuple(suffixes)
        self.all_hosts = all_hosts

    def __contains__(self, host):
        return self.all_hosts or host in self.exact or host.endswith(self.suffixes)


def snapshot_hosts(names, all_hosts=False):
    """An omitted policy differs from an empty or malformed allowlist."""
    if names is None and not all_hosts:
        return None
    if names is not None and all_hosts:
        raise ValueError('choose --allow-host or --allow-all-hosts, not both')
    exact, suffixes = set(), set()
    for name in names or ():
        wildcard = name.startswith('*.')
        base = name[2:] if wildcard else name
        try:
            if not base.isascii() or _snapshot_url(base).hostname != base.lower():
                raise ValueError
        except ValueError:
            raise ValueError("expected --allow-host example.com or '*.example.com'; "
                             "use --allow-all-hosts for all public hosts") from None
        if wildcard:
            # Require a label boundary. The apex needs its own exact rule.
            suffixes.add('.' + base.lower())
        else:
            exact.add(base.lower())
    return SnapshotHosts(exact, suffixes, all_hosts)


class SnapshotPool:
    """Job-local HTTP/1.1 connections. A socket belongs to one worker at a time."""
    def __init__(self, keep=True):
        import threading
        self.context = snapshot_tls()
        self.keep = keep
        self.crawl = None
        self.lock = threading.Lock()
        self.idle = []

    def connect(self, key, remaining):
        from contextlib import ExitStack
        import select
        import socket
        host, address = key
        with self.lock:
            for i in reversed(range(len(self.idle))):
                peer, tls, cleanup = self.idle[i]
                if peer == key:
                    self.idle.pop(i)
                    # Drop sockets with queued data or a pending EOF. Never
                    # retry a request after sending it on a reused socket.
                    if not select.select([tls], [], [], 0)[0]:
                        return tls, cleanup
                    cleanup.close()
        with ExitStack() as stack:
            raw = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            raw.settimeout(remaining())
            raw.connect((address, 443))
            raw.settimeout(remaining())
            tls = stack.enter_context(self.context.wrap_socket(raw, server_hostname=host))
            return tls, stack.pop_all()

    def recycle(self, stack, key, tls, response):
        # Never reuse a connection with ambiguous framing or unread data.
        if (not self.keep or response.will_close or response.version != 11
                or not response.isclosed() or tls.pending()):
            return
        with self.lock:
            if len(self.idle) < 6:
                self.idle.append((key, tls, stack.pop_all()))

    def close(self):
        for _, _, cleanup in self.idle:
            cleanup.close()
        self.idle.clear()


def reusable_asset(response, freshness=12):
    # Retain only explicitly public, immutable responses fresh for the entire
    # job. No shared HTTP cache, revalidation or replay of redirect chains.
    directives = {v.strip().lower() for v in response.getheader('Cache-Control', '').split(',')}
    ages = [v[8:] for v in directives if v.startswith('max-age=')]
    age = response.getheader('Age', '0')
    return ('public' in directives and 'immutable' in directives
            and all(v in ('public', 'immutable') or v.startswith('max-age=') for v in directives)
            and len(ages) == 1 and all(s.isascii() and s.isdecimal() and len(s) <= 12 for s in (ages[0], age))
            and int(ages[0]) - int(age) > freshness and response.getheader('Vary', '').lower() in ('', 'accept-encoding')
            and response.getheader('Set-Cookie') is None)


def _fetch(url, limit, allowed_hosts, kind, *, deadline=None, consume=None, context=None, with_type=False,
           check_page=None):
    """Return bytes and the final URL so relative references follow redirects."""
    import http.client
    import io
    import queue
    import socket
    import time

    if type(limit) is not int or not 0 < limit <= (HTML_MAX if kind == 'html' else ASSET_LIMIT):
        raise ValueError('invalid snapshot size limit')
    end = time.monotonic() + 10
    if deadline is not None:
        end = min(end, deadline)

    def remaining():
        seconds = end - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    class Stream(io.RawIOBase):
        # Bound wire overhead as well as the body. Recheck the deadline on every
        # raw read, including reads hidden inside HTTP header and chunk parsing.
        budget = limit + 65536

        def makefile(self, mode):
            return io.BufferedReader(self)

        def readable(self):
            return True

        def readinto(self, buffer):
            tls.settimeout(remaining())
            count = tls.recv_into(buffer)
            if context.crawl:
                context.crawl.consume(count)
            if consume:
                consume(count)
            self.budget -= count
            if self.budget < 0:
                raise _SnapshotError('snapshot response too large')
            return count

    try:
        parts = _snapshot_url(url)
        if context is None:
            context = SnapshotPool(keep=False)
        connection = 'keep-alive' if context.keep else 'close'
        accept = 'text/html' if kind == 'html' else '*/*'
        for hop in range(4):
            host = parts.hostname
            if allowed_hosts is not None and host not in allowed_hosts:
                raise _SnapshotBlocked('snapshot host not on allowlist')
            if check_page:
                check_page(parts, end, context)
            if context.crawl:
                context.crawl.consume(0)
            address = _snapshot_address(host, remaining)
            target = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            key = host, address
            tls, stack = context.connect(key, remaining)
            with stack:
                tls.settimeout(remaining())
                tls.sendall((f'GET {target} HTTP/1.1\r\nHost: {host}\r\n'
                             f'User-Agent: BloodSandbox/1.0\r\nAccept: {accept}\r\nAccept-Encoding: gzip\r\n'
                             f'Connection: {connection}\r\n\r\n').encode('ascii'))
                with http.client.HTTPResponse(Stream()) as response:
                    response.begin()
                    if response.status not in (301, 302, 303, 307, 308):
                        data = _snapshot_body(response, limit, kind, consume)
                        remaining()
                        if response.status == 200:
                            context.recycle(stack, key, tls, response)
                        if with_type:
                            reusable = hop == 0 and reusable_asset(response, 3600 if context.crawl else 12)
                            return data, parts, response.headers.get_content_type(), reusable
                        return data, parts
                    locations = response.headers.get_all('Location', [])
                    if hop == 3 or len(locations) != 1 or response.headers.defects:
                        raise _SnapshotError('invalid or excessive snapshot redirects')
                    parts = _snapshot_url(locations[0], parts.geturl())
                    # Drain only small, explicitly framed redirect bodies.
                    if (context.keep and not response.will_close and response.chunked
                            and response.getheader('Content-Length') is None
                            and response.getheader('Transfer-Encoding', '').lower() == 'chunked'
                            and len(response.read(4097)) <= 4096):
                        context.recycle(stack, key, tls, response)
    except _SnapshotError:
        raise
    except (queue.Empty, TimeoutError, socket.timeout):
        raise ValueError('snapshot request timed out') from None
    except Exception:
        raise ValueError('could not fetch HTTPS document') from None


def snapshot_tls():
    import ssl
    # Explicit system roots: ignore SSL_CERT_FILE, SSL_CERT_DIR and SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=ssl.get_default_verify_paths().openssl_cafile)
    return context


def fetch_html(url: str, limit: int, allowed_hosts=None) -> bytes:
    return _fetch(url, limit, allowed_hosts, 'html')[0]
