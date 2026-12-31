<h1 align="center">
  <a href="https://www.olostep.com/"><img src="docs/assets/banner.jpg" alt="Blood Sandbox by Olostep — olostep.com" width="100%"></a>
</h1>

<p align="center">
  <strong>Give your AI agent a computer. Not yours.</strong><br>
  Built in Blood. Runs Blood natively.<br>
  Write code, run tests and render web pages in a disposable local Linux VM.<br>
  No Docker. No cloud account. No API key.
</p>

<p align="center">
  <a href="LICENSE"><picture><source media="(max-width: 500px)" srcset="docs/assets/license-small.svg"><img src="docs/assets/license.svg" alt="License: MIT"></picture></a>
  <a href="docs/cli.md#platforms"><picture><source media="(max-width: 500px)" srcset="docs/assets/platform-small.svg"><img src="docs/assets/platform.svg" alt="Platform: Linux and macOS"></picture></a>
  <a href="https://github.com/anomalyco/blood"><picture><source media="(max-width: 500px)" srcset="docs/assets/blood-small.svg"><img src="docs/assets/blood.svg" alt="Written in Blood"></picture></a>
</p>

<p align="center">
  <a href="https://www.linkedin.com/company/olostep/"><picture><source media="(max-width: 500px)" srcset="docs/assets/linkedin-small.svg"><img src="docs/assets/linkedin.svg" alt="Follow us on LinkedIn"></picture></a>
  <a href="https://x.com/olostep"><picture><source media="(max-width: 500px)" srcset="docs/assets/x-small.svg"><img src="docs/assets/x.svg" alt="Follow us on X"></picture></a>
  <a href="https://www.olostep.com/"><picture><source media="(max-width: 500px)" srcset="docs/assets/visit-small.svg"><img src="docs/assets/visit.svg" alt="Visit olostep.com"></picture></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#use-cases">Use cases</a> ·
  <a href="#try-blood">Try Blood</a> ·
  <a href="#for-agents">For agents</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#commands">Commands</a> ·
  <a href="#one-live-page-two-outputs">Blood Browser</a> ·
  <a href="#docs">Docs</a>
</p>

## Quickstart

**Mac** · Apple Silicon, [macOS 12+ (12–14 experimental)](docs/macos.md#compatibility) and Xcode Command Line Tools. **Linux** · [Dedicated x86-64 KVM setup](docs/distribution.md#host-boundaries).

~~~sh
# macOS, as your normal user
curl -fsSL https://blood-sandbox.olostep.com/cli | sh
~~~

Run this twice. It prints `1` both times.

~~~sh
blood-sandbox run -- sh -c 'echo hello >> notes.txt; wc -l < notes.txt'
~~~

Each `run` gets a fresh Linux kernel and an empty workspace. When the command exits, `notes.txt` disappears. Your home directory is never mounted.

> **Developer preview.** The VM has no network adapter or shared host folders. For live pages, the host makes policy-checked HTTPS requests. Review generated code, use trusted sites and keep secrets out. This is not a hardened service for hostile workloads. [Security limits](SECURITY.md) · [Mac signing](docs/distribution.md#host-boundaries)

## Use cases

- **Learn Blood.** Edit Hello World, break a test and fix it in the [playground](#try-blood). No compiler to set up on your machine.
- **Run a Blood program.** `blood-sandbox run hello.blood` starts a fresh VM. Keep a [session](docs/cli.md#sessions) open for edits. Our checkout calculator rebuilt and ran in [79 ms](#benchmarks) after the first build.
- **Give your agent a scratchpad.** Let it write a script, run it and [check the report](#for-agents). Keep files between retries. Discard them when the job ends.
- **Crawl docs locally.** [Map a site and stream Markdown](#turn-docs-into-agent-context) to your agent. Page JavaScript runs in disposable Linux VMs, without mounting your home directory.
- **Try Blood Browser.** Capture an [allowlisted web page](#one-live-page-two-outputs) with JavaScript running inside the VM and no shared host folders. We took [10 screenshots in 439 ms](#benchmarks) from local HTML.

## Try Blood

The compiler, editor and offline guides come with the installer.

~~~sh
blood-sandbox playground
~~~

~~~text
blood> run
Hello, Blood!
blood> 6 * 7
42
blood> example loops
blood> run
15
~~~

Type `edit` and press **Ctrl-R** to run your changes. `exit` discards the VM. [Playground commands](docs/cli.md#blood-playground)

Type `tour` for 11 editable Blood demos. Try `tour airlock` to find a four-step race, then `flip` to fix it. [See the programs](examples/tour)

## For agents

Python writes a report. [Blood Browser](https://github.com/context-dot-dev/blood-browser) reads it in the same VM.

~~~sh
blood-sandbox install python browser
blood-sandbox agent --languages python --browser <<'JSON'
{"op":"run","language":"python","source":"open('report.html','w').write(f'<h1>Total: ${3 * 14}</h1>')"}
{"op":"browser","action":"markdown","name":"report.html"}
JSON
~~~

One JSON result per line. The last one contains `"stdout":"# Total: $42\n"`. Close stdin and the VM is gone. [Agent protocol](docs/agents.md)

## Benchmarks

**Five builds in 1.52 seconds.** We added shipping, discounts and tax to a small Blood checkout calculator. Each edit after the first build took a median **79 ms** to compile and run in the same VM.

| Task, including startup and cleanup | One VM | Fresh VM per step | Speedup from reuse |
| --- | ---: | ---: | ---: |
| Compile and run 5 versions of the calculator | **1.52 s** | 6.10 s | 4.0× |
| Calculate 10 CSV totals (500 orders each) | **675 ms** | 3.16 s | 4.7× |
| Convert 10 HTML reports to Markdown | **428 ms** | 3.08 s | 7.2× |
| Screenshot 10 reports at 1280×720 | **439 ms** | 3.10 s | 7.1× |

<sub>Apple M5 Pro · six runs per task · local files, no network or model time. Direct macOS screenshots took 80 ms. Reuse saves VM startups, not rendering time. <a href="docs/mac-benchmarks.md#blood-edits">Blood edits</a> · <a href="docs/mac-benchmarks.md#agent-tasks">Agent tasks</a></sub>

**Running lots of short commands?** In separate local Linux tests, Blood Sandbox finished the full session in:

- **31% less time** than [E2B Embed](docs/e2b.md) for 25 shell commands (180 vs. 260 ms).
- **34% less time** than [Daytona v0.190.0](docs/daytona.md#interactive-session) for 100 shell commands (304 vs. 463 ms).

<sub>Medians from startup through teardown, not hosted services. Both alternatives returned the first result sooner. Daytona also won the <a href="docs/daytona.md#mixed-workload">mixed workload</a> with a cold build.</sub>

## Commands

| I want to… | Run |
| --- | --- |
| Experiment with Blood | `blood-sandbox playground` |
| Compile and run a Blood file | `blood-sandbox run hello.blood` |
| Open a disposable Linux shell | `blood-sandbox shell` |
| Add Python, JavaScript, TypeScript and Bash | `blood-sandbox install python node bash` |
| Run a Python script | `blood-sandbox run script.py` |
| Discover tools and limits as JSON | `blood-sandbox --json help` |

`blood-sandbox help` lists every command. [Full CLI guide](docs/cli.md)

## One live page, two outputs

One VM, one page load. Get Markdown and a screenshot from the same Blood Browser tab:

~~~sh
blood-sandbox install browser
blood-sandbox browser markdown https://olostep.com/quote \
  --allow-host olostep.com --allow-host www.olostep.com \
  --viewport 760x330 --screenshot quote.png
~~~

Allow both names because the page redirects to `www`. For a trusted page that loads assets from multiple CDNs, allow any public HTTPS host, including third-party trackers. Private addresses stay blocked.

~~~sh
blood-sandbox browser screenshot https://olostep.com/quote --allow-all-hosts -o full.png
~~~

[Host rules and limits](docs/cli.md#blood-browser) · [Network policy](SECURITY.md#host-side-html-imports)

<details>
<summary>See the screenshot and Markdown</summary>

![Blood Browser rendering of the Olostep quote](docs/assets/quote-styled.png)

~~~md
# Example quote

"The way we’re going to ratchet up our species is to take the best and spread it
around to everybody. So that everybody grows up with better things and starts to
understand the subtlety of better things"
~~~

</details>

### Turn docs into agent context

**A local JavaScript crawler, no API key.** Blood Browser runs page code inside disposable VMs. The host checks HTTPS requests against your [network policy](SECURITY.md#host-side-html-imports). No cloud fallback.

~~~sh
blood-sandbox scrape https://olostep.com/quote
blood-sandbox map https://docs.olostep.com --limit 5
blood-sandbox crawl https://docs.olostep.com --limit 3
~~~

`map` shows a site's links as a tree by URL path (`--format list` for one URL per line). `crawl` streams one JSON line per page with its URL and Markdown or an error. Use `--no-js` to skip page scripts.

**[New in v0.1.11](docs/cli.md#web-helpers):** Map or crawl up to 1,000 pages and resume interrupted crawls. Already installed? Run `blood-sandbox upgrade`.

~~~sh
blood-sandbox crawl https://docs.olostep.com --limit 1000 --max-depth 3 \
  --allow-host docs.olostep.com --resume docs-state -o docs.jsonl
~~~

[1,000 JavaScript-rendered pages in 4.47 s](bench/README.md#sandboxed-crawl) on an M5 Pro with local fixtures and pacing off. Live crawls space page requests 100 ms apart by default.

## Docs

[Install & upgrade](docs/distribution.md) · [Build from source](docs/cli.md#build-from-source) · [Sessions](docs/cli.md#sessions) · [TypeScript SDK](docs/cli.md#typescript-sdk) · [Architecture](docs/design.md) · [Contributing](CONTRIBUTING.md)

[MIT](LICENSE) · [Third-party licenses](THIRD-PARTY.md)

**Why we built it.** At [Olostep](https://www.olostep.com/), we wanted agents to experiment without touching our working files. We wrote the CLI, runtime and guest agent in [Blood](https://github.com/anomalyco/blood) and put the compiler in the VM so you can experiment too.
