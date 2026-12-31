SHELL := /bin/sh
PACKS ?= blood
BLOOD := .build/blood
ZIG := .build/zig-aarch64-macos-0.15.2/zig
MAC_TARGET := -mmacosx-version-min=12.0
MAC_CFLAGS := -O2 -Wall -Wextra -Werror -Wunguarded-availability $(MAC_TARGET)
MAC_LINK = clang -O2 $(MAC_TARGET) -Wno-override-module .build/cli-ir/*.ll .build/bridge.o .build/leases.o .build/adapter.o -framework Foundation -framework Virtualization
export BLOOD_OFFLINE := 1
export ZIG_GLOBAL_CACHE_DIR := $(CURDIR)/.build/zig-cache
.NOTPARALLEL:
.PHONY: bootstrap build check test image browser-image acceptance browser-test userland full-image macos-preview

build: .build/blood-sandbox image

bootstrap:
	sh images/fetch.sh

check:
	$(BLOOD) check
	$(BLOOD) lint
	$(BLOOD) test wire
	$(BLOOD) test runtime
	python3 tests/architecture.py
	python3 tests/packs.py
	python3 tests/installer_ui.py
	python3 tests/installer_path.py
	python3 tests/installer_guest.py
	python3 tests/paired.py
	/usr/bin/python3 -IS tests/snapshot.py
	/usr/bin/python3 -IS tests/pdf.py
ifeq ($(shell uname -s),Darwin)
	clang $(MAC_CFLAGS) tests/macos_wait.c -o .build/test-macos-wait
	.build/test-macos-wait
endif

.build/agent: workspace.blood $(wildcard pkg/guest/* pkg/protocol/* pkg/native/stream.h)
	$(BLOOD) build guest.main --target aarch64-unknown-linux-musl --emit ir -o .build/guest-ir
	$(ZIG) cc -target aarch64-linux-musl -O2 -static -s -Wno-override-module .build/guest-ir/*.ll pkg/guest/linux.c -o $@

# The PDF reader is a separate Blood workspace, cross-built like the agent.
READER := $(shell find reader -name '*.blood')
.build/blood-pdf: $(READER)
	cd reader && ../$(BLOOD) build bpdf.main --target aarch64-unknown-linux-musl --emit ir -o ../.build/pdf-ir
	$(ZIG) cc -target aarch64-linux-musl -O2 -static -s -Wno-override-module .build/pdf-ir/*.ll -o $@

.PHONY: reader-check pdf-image pdf-test
reader-check:
	cd reader && ../$(BLOOD) check
	cd reader && ../$(BLOOD) test bpdf
	cd reader && ../$(BLOOD) test bloodonnx

pdf-image: .build/agent .build/blood-pdf
	python3 images/languages.py --packs pdf
	python3 images/assemble.py --packs pdf

pdf-test: .build/blood-sandbox pdf-image
	python3 tests/pdf.py --vm

ifneq ($(findstring pdf,$(PACKS)),)
image: .build/blood-pdf
linux: $(LINUX)/blood-pdf
endif

image: .build/agent userland
	python3 images/assemble.py --packs '$(PACKS)'

userland:
	python3 images/languages.py --packs '$(PACKS)'

full-image: .build/agent
	python3 images/languages.py --packs all
	python3 images/assemble.py --packs all

macos-preview: build
	python3 tests/macos_bundle.py

browser-image: .build/agent
	python3 images/languages.py --packs browser
	python3 images/assemble.py --packs browser

browser-test: .build/blood-sandbox browser-image
	python3 tests/browser.py

acceptance: build
	python3 tests/boots.py 100
	python3 tests/disposable.py
	python3 tests/sessions.py
	python3 tests/playground.py

test: check acceptance browser-test full-image
	python3 tests/selection.py
	python3 tests/languages.py
	python3 tests/sessions.py --full
	python3 tests/relocation.py
	python3 tests/agent.py

ADAPTER := pkg/cli/snapshot.py pkg/cli/assets.py pkg/cli/markdown.py pkg/cli/page.py pkg/cli/web.py pkg/cli/crawl.py pkg/cli/pdf.py pkg/cli/agent.py pkg/cli/playground.py pkg/cli/adapter.py \
           $(wildcard examples/tour/*.blood)
.build/adapter.inc: Makefile packaging/embed.py $(ADAPTER)
	python3 packaging/embed.py $(ADAPTER) > $@.tmp
	mv $@.tmp $@

.build/blood-sandbox: Makefile packaging/macos/deployment.py .build/adapter.inc workspace.blood $(wildcard pkg/cli/* pkg/runtime/* pkg/protocol/* pkg/native/* pkg/apple/*)
	$(BLOOD) build cli.main --emit ir -o .build/cli-ir
	# Blood 0.0.23 emits strong references to macOS 14.4 wait APIs. Route only
	# the generated host declarations and calls through our availability checks.
	perl -pi -e 's/\@os_sync_/\@bs_sync_/g if /^(declare | +%.* = call ).*\@os_sync_/' .build/cli-ir/*.ll
	clang $(MAC_CFLAGS) -fobjc-arc -c pkg/apple/bridge.m -o .build/bridge.o
	clang $(MAC_CFLAGS) -c pkg/apple/wait.c -o .build/wait.o
	clang $(MAC_CFLAGS) -c pkg/native/leases.c -o .build/leases.o
	clang $(MAC_CFLAGS) -I.build -c pkg/native/adapter.c -o .build/adapter.o
	$(MAC_LINK) .build/wait.o -o $@.tmp
	python3 packaging/macos/deployment.py $@.tmp
	codesign -f -s - -i blood-sandbox --entitlements pkg/apple/entitlements.plist $@.tmp
	mv $@.tmp $@

.PHONY: macos-compat-test
macos-compat-test: .build/blood-sandbox
	clang $(MAC_CFLAGS) -DBS_TEST_LEGACY_WAIT -c pkg/apple/wait.c -o .build/wait-legacy.o
	$(MAC_LINK) .build/wait-legacy.o -o .build/compat-test-cli
	codesign -f -s - --entitlements pkg/apple/entitlements.plist .build/compat-test-cli
	python3 tests/macos_target.py .build/compat-test-cli

.PHONY: release-preview distribution-test
distribution-test: .build/blood-sandbox full-image linux-full
	python3 tests/distribution.py

RELEASE_VERSION ?= v0.1.0
RELEASE_DIR ?= .build/private-$(RELEASE_VERSION)
release-preview: .build/blood-sandbox full-image linux-full
	python3 packaging/release.py --version '$(RELEASE_VERSION)' --output '$(RELEASE_DIR)' --preview

# Cross-build the dedicated Linux test bundle on the development Mac.
LINUX := .build/linux
XCC := $(ZIG) cc -target x86_64-linux-musl -march=x86_64_v3 -O2 -static -s -Wno-override-module
.PHONY: linux linux-full linux-assets
linux-assets:
	sh images/x86.sh

$(LINUX)/agent: workspace.blood $(wildcard pkg/guest/* pkg/protocol/* pkg/native/stream.h)
	mkdir -p $(LINUX)
	$(BLOOD) build guest.main --target x86_64-unknown-linux-musl --emit ir -o $(LINUX)/guest-ir
	$(XCC) $(LINUX)/guest-ir/*.ll pkg/guest/linux.c -o $@

$(LINUX)/blood-pdf: $(READER)
	mkdir -p $(LINUX)
	cd reader && ../$(BLOOD) build bpdf.main --target x86_64-unknown-linux-musl --emit ir -o ../$(LINUX)/pdf-ir
	$(XCC) $(LINUX)/pdf-ir/*.ll -o $@

$(LINUX)/blood-sandbox: .build/adapter.inc workspace.blood $(wildcard pkg/cli/* pkg/runtime/* pkg/protocol/* pkg/native/* pkg/firecracker/*)
	mkdir -p $(LINUX)
	$(BLOOD) build cli.main --target x86_64-unknown-linux-musl --emit ir -o $(LINUX)/cli-ir
	$(XCC) -Wno-unused-command-line-argument $(LINUX)/cli-ir/*.ll -I.build pkg/native/adapter.c pkg/native/leases.c pkg/firecracker/bridge.c -o $@

linux: linux-assets $(LINUX)/agent $(LINUX)/blood-sandbox
	python3 images/languages.py --arch amd64 --packs '$(PACKS)'
	python3 images/assemble.py --arch amd64 --packs '$(PACKS)'

linux-full: PACKS=all
linux-full: linux

.PHONY: comparator
comparator: linux-full
	python3 images/assemble.py --arch amd64 --comparator
