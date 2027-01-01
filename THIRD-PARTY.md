# Third-party software and marks

The [MIT license](LICENSE) covers Blood Sandbox's original software and documentation. Building it also downloads tools and guest components. Their licenses are independent of this repository's license.

| Component | Use | Terms and provenance |
| --- | --- | --- |
| [Blood 0.0.23](https://github.com/anomalyco/blood) | Host and guest builds, in-guest compiler and standard library | [MIT](https://github.com/anomalyco/blood/blob/v0.0.23/LICENSE) |
| [Blood Browser 0.1.14](https://github.com/context-dot-dev/blood-browser) | Browser inside the guest | [MIT](https://github.com/context-dot-dev/blood-browser/blob/v0.1.14/LICENSE) and [third-party notices](https://github.com/context-dot-dev/blood-browser/blob/v0.1.14/THIRD-PARTY.md) |
| Blood `pdf` and `image` packages 0.0.23 | PDF structure and JPEG decoding in [`reader/`](reader/README.md), trimmed | [MIT](reader/pkg/pdf/LICENSE) |
| [bloodonnx](https://github.com/kishorek/bloodonnx) at `74c4abde` | Runs the letter model in `reader/`, changed to use less memory | [MIT](reader/pkg/bloodonnx/LICENSE) |
| [PP-OCRv5 English recognition model](https://github.com/PaddlePaddle/PaddleOCR) | Reads scanned pages in the optional `pdf` pack; fetched from [hemoglyph](https://github.com/kishorek/hemoglyph) by digest | [Apache-2.0](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE) |
| Firecracker and jailer 1.19.0 | Linux host | [Apache-2.0](https://github.com/firecracker-microvm/firecracker/blob/v1.19.0/LICENSE) |
| Linux kernel and BusyBox | Guest boot and utilities | [Linux](https://www.kernel.org/doc/html/latest/process/license-rules.html) and [BusyBox](https://busybox.net/license.html) GPL terms; see [ARM64](images/fetch.sh) and [x86-64](images/x86.sh) inputs |
| Debian packages, including Python, Bash, Clang and LLD | Full guest userland | Per-package copyright files under `/usr/share/doc` in the full guest. Package lists: [ARM64](images/debian-arm64.lock), [AMD64](images/debian-amd64.lock) |
| Node.js 22.24.0 | JavaScript and TypeScript execution | Upstream `LICENSE` included at `/tools/node-LICENSE` in the full guest |
| SquashFS tools 4.7.5 | Build-only filesystem writer | [Upstream source and GPL terms](https://github.com/plougher/squashfs-tools/tree/4.7.5) |
| Zig 0.15.2 | Build and cross-link tools | [Zig](https://ziglang.org/) distribution license and bundled library notices |

The public developer installer distributes Olostep binaries, setup code and a signed recipe with a `NOTICES.txt` covering the bundled runtime. It fetches pinned upstream packages on the host and builds the guest locally; the public bucket does not redistribute prebuilt guest disks, kernels, toolchains, Firecracker or browser packages.

The [asset digests](images/assets.sha256), [x86 digests](images/x86.sha256) and [userland recipe](images/languages.py) identify inputs. This index is not a complete set of redistribution notices. Before distributing any VM image, executable bundle or installer, review the actual contents, preserve required notices and supply corresponding source where required.

The optional [comparison harness](bench/README.md) runs the unmodified [Daytona v0.190.0 runner](https://github.com/daytonaio/daytona/tree/v0.190.0) and [Docker Engine](https://docs.docker.com/engine/) as separate programs. Neither is included in Blood Sandbox. Their own licenses apply.

The [Olostep wordmark](https://www.olostep.com/brand), LinkedIn and X marks identify their respective owners. This project does not grant trademark rights.
