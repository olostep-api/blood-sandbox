"""Bounded site helpers. Only the trusted CLI caller can start a web job."""
import threading
import time

PAGE_LINKS = r"""
(() => {
  const links = new Set();
  let size = 0;
  for (const a of document.querySelectorAll('a[href]')) {
    if (a.hasAttribute('download') || /(^|\s)nofollow(\s|$)/i.test(a.rel)) continue;
    const url = a.href;
    if (typeof url !== 'string' || !url.startsWith(location.origin + '/')) continue;
    const key = url.split('#')[0];
    if (key.length > 4096 || links.has(key)) continue;
    links.add(key);
    size += key.length;
    if (links.size >= 1024 || size >= 262144) break;
  }
  return Array.from(links);
})()
"""


def page_key(parts):
    return parts._replace(netloc=parts.hostname, path=parts.path or '/', fragment='').geturl()


NON_HTML = ('.pdf', '.txt', '.json', '.xml', '.csv', '.zip', '.gz', '.tar', '.mp4', '.mp3',
            '.webm', '.mov', '.jpg', '.jpeg', '.svg', '.png', '.gif', '.webp', '.css', '.js')


def page_links(url, candidates):
    # The DOM filter saves bytes. Only this host-side check establishes scope.
    base = _snapshot_url(url)
    if not isinstance(candidates, list) or len(candidates) > 1024:
        raise ValueError('invalid browser links')
    seen = {page_key(base)}
    links = []
    for value in candidates:
        if not isinstance(value, str) or not value.startswith('https://'):
            continue
        try:
            parts = _snapshot_url(value)
        except ValueError:
            continue
        if parts.path.lower().endswith(NON_HTML):
            continue
        key = page_key(parts)
        if parts.hostname == base.hostname and key not in seen:
            links.append(key)
            seen.add(key)
    return links


def exclusions(body):
    # Conservative subset: honor both wildcard and BloodSandbox disallows.
    # An Allow exception never expands the scope of this small crawler.
    groups = set()
    rules = []
    started = False
    for line in body.decode('utf-8-sig').splitlines():
        name, sep, value = line.partition('#')[0].partition(':')
        if not sep:
            continue
        name, value = name.strip().lower(), value.strip()
        if name == 'user-agent':
            if started:
                groups.clear()
                started = False
            groups.add(value.lower())
        elif groups:
            started = True
            if not groups.intersection(('*', 'bloodsandbox')):
                continue
            if name == 'disallow' and value:
                rules.append(value)
            if name in ('crawl-delay', 'request-rate') and value not in ('', '0'):
                raise _SnapshotBlocked('robots.txt requests pacing; crawl stopped')
    return rules


def matches_path(pattern, path):
    # Only '*' and trailing '$' have special meaning. Never evaluate remote regexes.
    anchored = pattern.endswith('$')
    chunks = pattern.removesuffix('$').split('*')
    if not path.startswith(chunks[0]):
        return False
    offset = len(chunks[0])
    if len(chunks) == 1:
        return not anchored or offset == len(path)
    for piece in chunks[1:-1]:
        offset = path.find(piece, offset)
        if offset < 0:
            return False
        offset += len(piece)
    return path.endswith(chunks[-1], offset) if anchored else chunks[-1] in path[offset:]


class CrawlScope:
    def __init__(self, allowed, delay=0):
        self.allowed = allowed
        self.host = None
        self.rules = {}
        self.visited = set()
        self.lock = threading.Lock()
        self.pacing = threading.Lock()
        self.delay = delay
        self.next_request = 0

    def seen(self, url):
        with self.lock:
            return url in self.visited

    def check(self, parts, deadline, context):
        # Called before DNS for every navigation hop, including HTTP redirects.
        from urllib.parse import unquote
        host = parts.hostname
        if self.host and host != self.host:
            raise _SnapshotBlocked('redirect leaves crawl host')
        key = page_key(parts)
        with self.lock:
            if key in self.visited:
                raise _SnapshotBlocked('already visited')
            self.visited.add(key)
            if host not in self.rules:
                try:
                    body, _ = _fetch('https://' + host + '/robots.txt', 512 * 1024,
                                     {host} if self.host else self.allowed, 'robots',
                                     deadline=deadline, context=context)
                    self.rules[host] = exclusions(body)
                except _SnapshotBlocked:
                    raise
                except ValueError:
                    raise _SnapshotBlocked('could not verify robots.txt') from None
        path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
        decoded = unquote(path)
        if any(matches_path(rule, path) or matches_path(unquote(rule), decoded)
               for rule in self.rules[host]):
            raise _SnapshotBlocked('page excluded by robots.txt')
        if self.delay:
            with self.pacing:
                if deadline is not None and self.next_request >= deadline:
                    raise _SnapshotError('document pacing exceeds deadline')
                delay = self.next_request - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self.next_request = time.monotonic() + self.delay


def site_map(opt, limit, allowed, result):
    if opt.max_depth > 1:
        return LinkMap(opt, limit, allowed, None).run(result)
    budget = CrawlBudget(opt)
    status, phase, _, err, _ = run_browser(
        opt, allowed, lambda browser: browser.visit(opt, opt.source, limit, result), crawl=budget)
    if failure := budget.failure():
        return failure
    if status:
        return status, phase, b'', err
    links = result.pop('links')[:opt.limit]
    result.update(count=len(links), mediaType='text/plain')
    return map_output(opt, opt.source, links, result)


TREE_DEPTH = 64


def site_tree(source, links):
    """Nest same-host URLs by path segment, in discovery order.

    A node is {'url', 'page', 'children'}. 'page' is False for a path prefix that
    no discovered URL names (e.g. /blog/2024 above /blog/2024/post). A query string
    is one more level below its path. URLs that land on the same node (for example
    /docs and /docs/) keep the first as 'url' and list the rest in 'also'.
    """
    from urllib.parse import urlsplit, urlunsplit
    hosts = [urlsplit(url).hostname for url in links]
    start = urlsplit(source)
    host = start.hostname if start.hostname in hosts or not hosts else hosts[0]  # After a redirect.
    root = {'url': urlunsplit(('https', host, '/', '', '')), 'page': False, 'children': {}}
    for url in [source, *links]:
        parts = urlsplit(url)
        node, path = root, ''
        if parts.hostname != host:
            keys = [url]  # Never nest another host under this one.
        else:
            keys = [s for s in parts.path.split('/') if s]
            if len(keys) > TREE_DEPTH:  # Bound recursion; keep the tail as one segment.
                keys[TREE_DEPTH - 1:] = ['/'.join(keys[TREE_DEPTH - 1:])]
            keys += ['?' + parts.query] if parts.query else []
        for key in keys:
            if not key.startswith('?') and key != url:
                path += '/' + key
            if key not in node['children']:
                node['children'][key] = {'url': urlunsplit(('https', host, path, '', '')),
                                         'page': False, 'children': {}}
            node = node['children'][key]
        if not node['page']:
            node['page'], node['url'] = True, url
        elif url != node['url']:
            node.setdefault('also', []).append(url)

    def finish(node):
        out = {'url': node['url'], 'page': node['page']}
        if 'also' in node:
            out['also'] = node['also']
        out['children'] = [finish(child) for child in node['children'].values()]
        return out
    return finish(root)


def tree_text(node, depth=0):
    """Indented outline, two spaces per level; '(no page)' marks a bare path prefix."""
    lines = ['  ' * depth + node['url'] + ('' if node['page'] else '  (no page)')]
    lines += ['  ' * depth + url for url in node.get('also', ())]
    for child in node['children']:
        lines += tree_text(child, depth + 1)
    return lines


def map_output(opt, source, links, result):
    if opt.format == 'list':
        return site_output(opt, result, ''.join(url + '\n' for url in links).encode())
    # The start address as typed may lack https:// or carry a #fragment; use the page it names.
    tree = site_tree(page_key(_snapshot_url(source)), links)
    if opt.format == 'json':
        import json
        result['mediaType'] = 'application/json'
        # Compact: indentation would double the size and reach the 1 MiB limit sooner.
        return site_output(opt, result, (json.dumps(tree, separators=(',', ':')) + '\n').encode())
    return site_output(opt, result, ('\n'.join(tree_text(tree)) + '\n').encode())


def site_output(opt, result, out):
    if len(out) > MIB:
        return 125, 'truncated', b'', b'output exceeds 1 MiB; lower --limit\n'
    result['bytes'] = len(out)
    if opt.output != '-':
        save_artifact(opt.output, out)
        result['path'] = opt.output
        out = b''
    return 0, 'execution', out, b''
