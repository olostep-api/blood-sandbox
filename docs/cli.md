# Blood Sandbox CLI

Start with the [quickstart](../README.md#quickstart) or [verified installation and upgrades](distribution.md). For JSON Lines and one-shot JSON, see the [agent guide](agents.md).

## Commands

Use `blood-sandbox help`, `blood-sandbox --help` or `blood-sandbox -h` to list commands. Ask for help on one command to see its syntax and examples. Help works offline without starting a VM.

~~~sh
blood-sandbox help run
blood-sandbox create --help
blood-sandbox run -- uname --help   # Show help for uname inside the guest
~~~

| Command | What it does |
| --- | --- |
| `playground [--ttl 10m]` | Try [Blood](#blood-playground) in a disposable editor with examples, tests and offline guides. |
| `run FILE` or `run -- COMMAND` | Run a file or command in a fresh VM. Use `run --lang LANG -` for stdin. |
| `shell [--ttl 10m]` | Open a [disposable Linux shell](#linux-shell) with persistent variables and working directory. |
| `browser screenshot` or `browser markdown` | Render a [live HTTPS snapshot](#blood-browser), stdin or workspace file. Use `--allow-host` to restrict destinations. |
| `scrape`, `map`, `crawl` | [Extract Markdown, find links or follow them](#web-helpers) with the browser pack. |
| `pdf FILE`, `pdf URL` or `pdf -` | Turn a PDF into [Markdown](#pdf-to-markdown), scanned pages included. Source builds only for now. |
| `agent` | Keep one VM open for [JSON Lines requests](agents.md), and discard it on EOF. |
| `--json help` | Discover [agent operations and limits](#for-agents). |
| `doctor` | Check the host and selected runtime packs without booting. |
| `create --name ID [--ttl 10m]` | Start a [session](#sessions) with a reusable workspace. |
| `exec ID FILE` or `exec ID -- COMMAND` | Run a file or command in that session. |
| `write ID NAME` or `read ID NAME` | Copy text from stdin to the workspace or return a file on stdout. |
| `ls` | List your sessions. |
| `inspect ID` | Check readiness and network status. |
| `destroy ID` | Stop the VM and discard its workspace. |
| `help [COMMAND]` | List commands or explain one of them. |

The managed installer also provides four commands that aren't part of a source build:

| Command | What it does |
| --- | --- |
| `install PACK...` | Add `python`, `node`, `bash` or `browser` at the installed version. |
| `upgrade` | Update the CLI and keep the selected packs. |
| `version` or `--version` | Show the version, platform and installed packs. |
| `uninstall --yes` | Remove the managed installation. Stop running sandboxes first. |

## Choose your tools

The default build includes Blood and BusyBox `sh`. Optional tools are separate read-only disks. With the installer, use `blood-sandbox install python browser` to add packs. With a [source build](#build-from-source), use `make build PACKS=blood,python,browser` instead. Then **select** which ones a VM gets. Startup never downloads anything. A missing pack fails before boot.

~~~sh
blood-sandbox run --languages python -- python3 -V
blood-sandbox run --languages none -- id -u
blood-sandbox create --name scrape --languages blood,python --browser
blood-sandbox destroy scrape
~~~

Use `make build PACKS=all` to prepare everything the installer offers. Pack names are `blood`, `python`, `node`, `bash` and `browser`, plus `pdf` in source builds (`PACKS=all,pdf`). JavaScript and TypeScript share the Node disk. Rebuilding with fewer packs excludes the others from the manifest and the offline bundle, even if the build cache still has them.

For files, `run` infers the language from the extension. For stdin, use `--lang`. Either one selects that runtime automatically unless you pass an explicit list. For commands and named sessions, `--languages` replaces the default list; `none` leaves only the shell and basic utilities. `--browser` is independent. Sessions keep the same selection until destroyed.

~~~sh
printf 'print(6 * 7)\n' | blood-sandbox run --lang python -
blood-sandbox run --count 2 -- cat /proc/sys/kernel/random/boot_id
~~~

The full image runs **Blood** (`.blood`), **Python** (`.py`), **JavaScript** (`.js`), **TypeScript** (`.ts`) and **Bash** (`.sh`). Node strips TypeScript types without type-checking. Blood programs use the [app.main entry point](../examples/blood/hello.blood).

## Blood playground

Run `blood-sandbox playground` to try Blood without installing a host compiler. The [installer](distribution.md) includes the playground by default since v0.1.6. If you're on v0.1.5, stop your VMs and run `blood-sandbox upgrade` first.

The prompt opens with an editable `main.blood` and its first test. Try:

~~~text
blood> run
Hello, Blood!
blood> 6 * 7
42
blood> example loops
blood> run
15
~~~

- **Change the code.** Type `edit`, use the arrow keys, then **Ctrl-R** to save and run, **Ctrl-D** to save or **Ctrl-G** to cancel. Try changing the greeting and running `test`. `show` prints the source. `undo` swaps the last two versions.
- **Explore.** Use `example hello`, `example functions` or `example loops`. Try `check`, `test`, `guide language`, `guide list` or `help`. Expressions compile as separate programs, not a stateful REPL. Simple integer arithmetic defaults to `i64`; use explicit types when Blood needs them.
- **Paste a program.** Type `paste`, supply a complete `namespace app` source file and end with `.` on its own line. This also works over a pipe or without a curses terminal. The source limit is 16,128 UTF-8 bytes.
- **Finish.** At the prompt, `exit` or Ctrl-D discards the VM. `--ttl 30m` changes the default 10-minute lifetime (maximum 60 minutes). The project and compiler cache share one offline VM. Compilation errors are recoverable; a command timeout or output overflow ends the session. Use trusted code and no secrets.

### Interactive Blood tour

In v0.1.8 or later, type `tour` to browse 11 demos inspired by [blood-lang.org](https://blood-lang.org/). `tour NAME` loads a [real Blood program](../examples/tour), shows its source in a terminal and runs it or its tests. `flip` changes one line and repeats the experiment. Flip again to restore the original.

~~~text
blood> tour json
{"target":"Mimas","crater":"Herschel"}
blood> flip
{"target":"Mimas"}
blood> tour airlock
Both open: check A; check B; open A; open B;
blood> flip
No unsafe path
~~~

Output above omits source and hints. Try `tour month` then `flip` to see the compiler reject month 13. `tour vault` and `tour edits` run tests: flip to see a randomized failure shrink or a discount break free shipping. These errors are intentional. Use `flip` to recover, or `edit` to fix the code yourself.

`effects` swaps clocks, `views` borrows strings, `race` races local timers, `simd` searches bytes, `gzip` compresses a log and `beats` prints a drum pattern. The airlock explores a small model in plain Blood; it doesn't fetch `pkg/verify`. The tour needs no network or optional packs.

`example NAME` loads without running. `show`, `edit`, `run`, `test` and `undo` work as usual. `flip` refuses to overwrite custom edits. Piped input omits the interactive hints and source listing.

## Linux shell

~~~sh
blood-sandbox shell
# Inside Linux:
blood --version
cd /tmp
echo 42 > answer
cat answer
exit
~~~

One BusyBox `sh` process keeps your directory, variables and files until exit, Ctrl-D or expiry. Ctrl-C ends the sandbox. This is a line-oriented shell, not a guest PTY: no terminal editors or job control. You can also pipe in a script. Use `shell --languages none` for a smaller VM, or `shell --languages blood,python --browser` for a larger toolbox.

## Sessions

Use `run` for a clean VM every time. Use `create` and `exec` to keep files and the compiler cache between commands:

~~~sh
blood-sandbox create --name demo --ttl 10m
blood-sandbox exec demo -- sh -c 'echo 42 > answer'
blood-sandbox exec demo -- cat answer
blood-sandbox inspect demo
blood-sandbox ls
blood-sandbox destroy demo
~~~

Each command starts a new process. The workspace lasts until you destroy the VM or its lease expires. A timeout, output overflow or broken connection also ends the session.

<details>
<summary>Command limits and exit codes</summary>

- Names: 1–32 lowercase letters, digits, underscores or hyphens. TTL: 1–3,600 seconds (`s` or `m`), default 10 minutes, starting when the guest is ready.
- Source: 16,383 bytes. Commands: up to 64 arguments and 16,384 bytes including terminators. For `run` and `exec`, stdin supplies source. The separate `shell` command streams up to 1 MiB of stdin and uses its TTL as the deadline.
- Execution: 15 seconds per command or the remaining lease, whichever is shorter. Combined stdout and stderr: 1 MiB. Treat all returned bytes as untrusted.
- `--count` starts up to four independent VMs subject to capacity, then prints labeled text in request order. Use one VM for binary output.
- The CLI propagates guest status. It uses 64 for usage errors, 124 for timeouts and 125 for infrastructure or output-limit failures. The SDK distinguishes guest exits from sandbox errors.

</details>

## For agents

Use `blood-sandbox --json help` to discover operations, limits and examples. If your agent can keep a subprocess open, use the [JSON Lines loop](../README.md#for-agents). It can read and write guest files, execute commands, run source and render a workspace page. It cannot choose a host path, fetch a URL or access a different VM.

For tools that launch a separate process per call, use a named VM:

~~~sh
blood-sandbox --json help
(
  set -eu
  vm="demo-$$"
  blood-sandbox --json create --name "$vm" --languages python --browser
  trap 'blood-sandbox --json destroy "$vm"' EXIT
  blood-sandbox --json write "$vm" report.py <<'PY'
from pathlib import Path
Path("page.html").write_text(f"<h1>Answer: {6 * 7}</h1>")
PY
  blood-sandbox --json exec "$vm" -- python3 report.py
  blood-sandbox --json read "$vm" page.html
  blood-sandbox --json browser markdown --session "$vm" --file page.html
)
~~~

The last browser result includes `"stdout":"# Answer: 42\n"`. For one-off jobs, pipe code into `blood-sandbox --json run --lang python -`. The [agent contract](agents.md) covers discovery, compile-and-retry, exit codes and binary output.

## Blood Browser

**v0.1.5 accepts 10 MiB of HTML by default**, up from 120 KiB in v0.1.4. Use `--max-html-mib N` (1–16) for a different limit on a URL, stdin or workspace file.

~~~sh
blood-sandbox install browser
blood-sandbox browser screenshot olostep.com -o homepage.png
# Saved homepage.png
~~~

Blood Browser loads the page inside a VM and asks the host for CSS, scripts, images and fonts on demand. This includes resources added by scripts during page load. By default, the page may redirect to another public HTTPS host, but assets must come from the final page host. Use `--html-only` to skip asset downloads. This does not disable inline scripts.

Repeat `--allow-host` to restrict the page, redirects and assets to a list of hosts, including CDNs. In the [live page example](../README.md#one-live-page-two-outputs), `olostep.com` redirects to `www.olostep.com`. Remove the second `--allow-host` and the command stops with `snapshot host not on allowlist`. Host rules apply before DNS on every request. A blocked asset is omitted; a blocked page fails the command.

The v0.1.8 installer adds two options:

~~~sh
# The apex plus subdomains at any depth. Quote the wildcard for your shell.
blood-sandbox browser markdown olostep.com/quote \
  --allow-host olostep.com --allow-host '*.olostep.com'

# Include third-party CDNs and other public HTTPS hosts.
blood-sandbox browser screenshot olostep.com --allow-all-hosts -o full.png
~~~

`*.olostep.com` alone excludes `olostep.com`. Don't mix `--allow-all-hosts` with `--allow-host`. All modes keep private addresses blocked, enforce the same download limits and leave the VM offline.

Add `--screenshot page.png` to `markdown` for both outputs from a single page load. For live pages, the CLI reads Markdown from the rendered DOM in an isolated JavaScript context at the load event, then captures the same tab. Timers may still run between captures. Formatting can differ from [Blood Browser](https://github.com/context-dot-dev/blood-browser)'s native Markdown exporter, which handles stdin, workspace files and `--html-only`.

The host permits up to 160 asset requests (4 MiB each, 20 MiB combined, 12 seconds including the document). Failed or over-budget assets are skipped. No direct guest networking, fetch/XHR or additional document loads. Each output is limited to 1 MiB. See [network and content limits](../SECURITY.md#host-side-html-imports).

### Web helpers

These standalone commands require the browser pack. They use the same host policy and disposable Linux VMs as `browser`, with no cloud fallback. Available in v0.1.9 or later. Run `blood-sandbox upgrade` and `blood-sandbox install browser` if needed.

~~~sh
blood-sandbox scrape https://olostep.com/quote --screenshot quote.png -o quote.md
blood-sandbox map https://docs.olostep.com --limit 5
blood-sandbox crawl https://docs.olostep.com --limit 3 --max-depth 1 -o docs.jsonl
~~~

**From v0.1.10:** `browser`, `scrape`, `map` and `crawl` always use Blood Browser. JavaScript runs by default. Add `--no-js` to disable page scripts while still loading eligible styles, images and fonts. Script-generated content and links can disappear. Only explicit screenshot requests capture a PNG.

- `scrape` is shorthand for `browser markdown URL`, including `--html-only` and optional PNG capture.
- `map` lists distinct same-host HTTPS links in document order. It sees anchors added by JavaScript before load. It does not read a sitemap.
- `crawl` follows links breadth first and streams results in discovery order. It checks [robots.txt exclusions](../SECURITY.md#host-side-html-imports) before document requests.

#### Larger crawls (v0.1.11+)

With v0.1.11 and the browser pack, map up to **1,000 links** or crawl up to **1,000 pages**. For a site you are authorized to crawl:

~~~sh
blood-sandbox map https://docs.olostep.com --max-depth 2 --limit 1000 -o urls.txt
blood-sandbox crawl https://docs.olostep.com --limit 1000 --max-depth 3 \
  --allow-host docs.olostep.com --concurrency 3 --resume docs-state -o docs.jsonl
~~~

- `--limit` is a ceiling, not a target. For `crawl` it counts attempts including the start (default 5); for `map` it counts distinct discovered URLs (default 100). A site with fewer reachable links returns fewer records.
- `--max-depth` defaults to 1. A crawl accepts 0–10 hops (0 means the start only). A map accepts 1–10: depth 1 lists links without visiting them; greater depths follow links using crawl rules until the limit, without extracting Markdown. A listed URL is not a promise that robots rules permit visiting it. Check `attempted` and `mapFailures` in recursive map JSON.
- `--concurrency` selects 1–8 tabs (default 3). `--delay-ms` spaces document starts including redirects (default 100, range 0–1000); it does not pace individual assets. Keep the delay appropriate for the site. More tabs help when waiting on requests, not necessarily on local input.
- If a browser VM fails during a crawl, for example when a tab runs out of memory on a heavy page, its unfinished pages retry in a new VM with half as many tabs, in the same output order. A page that fails three VMs is recorded with an `error`; for the start page the crawl fails. The summary then reports `vmFailures` and the final `concurrency`. A slow page no longer holds up the other tabs; finished pages wait their turn so output order is unchanged.
- `--timeout` sets the wall budget in seconds (default 600, range 1–3600). `--max-download-mib` limits HTTP response bytes across documents, robots, redirects and assets (default 512, range 1–2048). Browser VMs rotate after at most 100 pages or sooner as time or transport limits approach. Heavy pages can still exceed a VM limit; reduce concurrency. Assets are counted per page, including cache hits.
- `--resume DIR` requires `-o FILE` outside that directory. Use a new private directory and the final seed hostname (no cross-host seed redirects in resume mode). Rerun the same command after interruption; you may adjust concurrency, pacing or budgets. Completed records including errors are reused. Pending requests can repeat. Budgets reset per invocation. Checkpoints contain page content and links, remain after success and must be trusted. Use a new state directory and output file to refresh.

Discovery ignores fragments, self-links, `nofollow`, download links and common non-HTML extensions (PDFs too, unless `crawl --pdf` is given). The browser samples up to 1,024 unique links or about 256 KiB of URL characters per page. Query strings remain distinct. `--allow-host` and `--allow-all-hosts` control the starting URL, redirects and assets. **Neither expands traversal** beyond the final starting hostname. Use only trusted sites you have permission to crawl.

`crawl` outputs JSON Lines with `url`, `depth`, `markdown` and `assets` on success. A failed child fetch produces an `error` record instead. A failed starting page, VM failure or exhausted job budget fails the command. Plain stdout flushes complete lines, so check the exit status even after receiving results. v0.1.11 caps **each JSON line** at 1 MiB. `-o` streams to a private temporary file and publishes a new file only on success. Use `--json crawl ... -o FILE` for large agent jobs: the single JSON response still limits inline stdout to 1 MiB. Check `count`, `failed`, `vms` and `downloadBytes`. The persistent `agent` cannot initiate web jobs.

#### PDFs in a crawl

~~~sh
blood-sandbox crawl https://example.com/papers --limit 50 --pdf -o papers.jsonl
~~~

With `--pdf`, `crawl` also reads the PDFs it finds on the same host, scanned pages included. It needs the `browser` and `pdf` packs: `make build PACKS=browser,pdf`.

- A PDF counts towards `--limit` and gets one line with `kind: "pdf"`, `pages` (how many it has) and `markdown`. Addresses without `.pdf` work too. The starting page itself must be HTML.
- Each PDF is read in its own fresh VM, one at a time, while the browser VM keeps loading pages. Output stays in discovery order, so lines behind a slow PDF appear once it is done.
- `--pdf-pages` limits the pages read from each PDF (default 50). A PDF with more pages, or more text than fits in a 1 MiB line, has `truncated: true`.
- A damaged or password-protected PDF, one over 32 MiB, one that takes over 300 seconds, or one that no longer fits in `--timeout` gets an `error` line and the crawl goes on. With `--resume`, running out of time ends the crawl instead, so a rerun can read the rest.
- [robots.txt](../SECURITY.md#host-side-html-imports), `--delay-ms` and `--max-download-mib` apply to PDFs as well.

### PDF to Markdown

The reader in [`reader/`](../reader/README.md) is written in Blood. The host passes the bytes to a fresh VM and never opens the PDF itself. The installer doesn't offer the `pdf` pack yet; build it with `make build PACKS=blood,pdf`.

~~~sh
blood-sandbox pdf report.pdf -o report.md
blood-sandbox pdf https://example.com/report.pdf --pages 1-3
blood-sandbox --json pdf - < scan.pdf
~~~

- Headings, lists, tables and columns become Markdown. `--text` gives plain lines instead. Repeated page headers and footers are left out.
- Pages that are only pictures are read as well (English and other Latin letters, no handwriting). Ten pages took 24 seconds on a MacBook Air (M4), so raise `--timeout` (default 120, at most 600 seconds) or choose `--pages` for a long scan. `--no-ocr` skips them. If a picture can't be decoded, the command says so on stderr.
- A PDF can have up to 32 MiB, and the output up to 8 MiB. Password-protected files are refused.
- URLs follow the [same host rules](#blood-browser) as `browser`: public HTTPS only, private addresses blocked, `--allow-host` to restrict redirects.
- The VM has 4 vCPUs (fewer on a smaller Mac) and 1 GiB. `crawl --pdf` [reads linked PDFs](#pdfs-in-a-crawl).

### Render your own HTML

No host request is needed for stdin or a [workspace file](#for-agents). Output files must be new.

~~~sh
blood-sandbox browser screenshot - --viewport 760x300 -o offline.png < examples/browser/offline.html
~~~

<p align="center"><img src="assets/offline.png" alt="Blood Browser output: Blood Sandbox — Rendered offline in a disposable Linux VM." width="560"></p>

## TypeScript SDK

The SDK calls the local CLI. It is not published to npm. With Node 22 and the Python pack built, run from the repository root:

~~~sh
npm --prefix sdk/typescript ci --ignore-scripts
npm --prefix sdk/typescript run build
~~~

Save this as `demo.mjs` in the repository root and run `node demo.mjs`:

~~~js
import { Sandbox } from "./sdk/typescript/dist/index.js";

const vm = await Sandbox.create({
  binary: "./.build/blood-sandbox",
  languages: ["blood", "python"], // [] for shell only
  browser: false,
  network: false,
});
try {
  const result = await vm.runCode("print(6 * 7)", { language: "python" });
  console.log(result.phase, result.exitCode, result.stdout.trim()); // execution 0 42
} finally {
  await vm.destroy();
}
~~~

[More examples](../sdk/typescript/test/guest.mjs) cover compiler diagnostics, a corrected retry in the same VM, cancellation and truncated output.

## Build from source

Building the CLI requires an Apple Silicon Mac with macOS 15+ for the upstream Blood compiler. Install Xcode Command Line Tools, Python 3.9+, the [GitHub CLI](https://cli.github.com/) with access to upstream releases, Make, Perl, tar, curl, shasum and OpenSSL. From the repository root, build the packs for the [agent example](../README.md#for-agents):

~~~sh
make bootstrap
make check build PACKS=blood,python,browser
export PATH="$PWD/.build:$PATH"
blood-sandbox doctor
blood-sandbox run examples/blood/hello.blood
# hello from Blood
blood-sandbox --json help
blood-sandbox browser screenshot example.com -o page.png
blood-sandbox shell
~~~

## Platforms

| Host | Backend | Getting started |
| --- | --- | --- |
| macOS · Apple Silicon | Virtualization.framework · ARM64 Linux guest | [Installer v0.1.11](../README.md#quickstart): 12+ ([12–14 experimental](macos.md#compatibility)). [Source builds](#build-from-source): 15+. |
| Linux · x86-64-v3 | Firecracker + jailer · KVM | [Dedicated test host](../infra/README.md). Cross-build on the Mac with `make linux` and the same `PACKS` option. The [managed Linux preview](distribution.md) also requires a dedicated host. |
