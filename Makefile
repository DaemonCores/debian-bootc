# Single entry point for all project actions (KT-1).
# Local runs and CI call the same targets.
# See docs/conventions/quality-targets.md for the full roadmap.
#
# Makefile structure follows cunegonde-ai/agentic-backend (the reference repo).

SHELL := /bin/bash -euo pipefail

# ---- Python venv (tools only — debian-bootc is not a Python package) ------ #

VENV = .venv
VBIN = $(VENV)/bin

# Shared checks and tooling (docstring gate, tests manifest, build context,
# documentation sync, reference generation, local boot test) live in
# DaemonCores-CI. The `ci-repo` target fetches it into the untracked `.ci/`
# directory on first use and fast-forwards it afterwards (best effort, so an
# offline run keeps the last copy). CI exports CI_REPO itself; set CI_REPO to
# a local checkout (e.g. ../DaemonCores-CI) to test uncommitted changes.
CI_REPO ?= .ci
CI_REPO_URL ?= https://github.com/DaemonCores/DaemonCores-CI.git

# The docs/ tree is a wiki checkout sibling; a plain CI checkout sees a
# dangling symlink, so ci-repo materialises it before the docs gates run.
WIKI_DIR ?= ../debian-bootc.wiki
WIKI_URL ?= https://github.com/DaemonCores/debian-bootc.wiki.git

# ---- file sets ------------------------------------------------------------ #

SHELL_SRCS := \
	src/buildisopreinstall/usr/sbin/policy-rc.d \
	src/buildisopreinstall/usr/libexec/debian-bootc/mok-stage \
	src/debianpreinstall/usr/sbin/policy-rc.d \
	workflows/bootc-debs-builder/preinstall/usr/sbin/policy-rc.d \
	workflows/bootc-debs-builder/ifupdown2/usr/sbin/domain-set \
	workflows/bootc-debs-builder/ifupdown2/usr/sbin/ifupdown2-autoconf \
	workflows/bootc-debs-builder/bootcpostinstall/usr/local/bin/bootc-finalize \
	workflows/bootc-debs-builder/bootcpostinstall/etc/kernel/postinst.d/zz-bootc-finalize

# DEBIAN/postinst files use `set -e` (POSIX sh, not full bash pipefail).
POSTINST_SRCS := \
	workflows/bootc-debs-builder/preinstall/output/bootc/DEBIAN/postinst \
	workflows/bootc-debs-builder/preinstall/output/ostree/DEBIAN/postinst \
	workflows/bootc-debs-builder/preinstall/output/bootupd/DEBIAN/postinst \
	src/basepostinstall/usr/libexec/debian-bootc/ostree-layout \
	src/basepostinstall/usr/libexec/debian-bootc/install-signature-policy src/basepostinstall/usr/libexec/debian-bootc/networkd-resolvconf \
	src/basepostinstall/usr/bin/autoupdate \
	workflows/bootc-debs-builder/preinstall/output/grub-efi-amd64-signed/DEBIAN/postinst \
	workflows/bootc-debs-builder/preinstall/output/grub-efi-arm64-signed/DEBIAN/postinst

CONTAINERFILES := Containerfile.base Containerfile Containerfile.iso Containerfile.bib

# Google Shell Style: 2 spaces, operators on the continuation line, indented case.
# Explicit flags: shfmt ignores .editorconfig once any flag is given (-ln).
SHFMT_FLAGS := -i 2 -bn -ci

YAML_SRCS := \
	config.yml \
	workflows/bootc-debs-builder/packages.yml \
	workflows/env.yml \
	workflows/tests.yml

PYTHON_SRCS := \
	src/buildisopreinstall/usr/libexec/debian-bootc/gen-recipe.py \
	src/buildisopreinstall/usr/libexec/debian-bootc/nvidia-eula-stage \
	src/buildisopreinstall/usr/libexec/debian-bootc/gpu-set-stage.py
PYTHON_TESTS := tests

# ---- venv bootstrap ------------------------------------------------------- #

$(VBIN)/python:
	@if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then \
		python3 -m venv $(VENV); \
	elif command -v python3.11 >/dev/null 2>&1; then \
		python3.11 -m venv $(VENV); \
	else \
		echo "No Python >= 3.11 found" >&2; exit 1; \
	fi

# Install the admission toolchain (lint, type, security).
# Versions pinned to match cunegonde-ai/agentic-backend setup.cfg [admission].
admission: $(VBIN)/python
	@$(VBIN)/pip install --quiet --upgrade \
		'ruff>=0.16.8' \
		'yapf>=0.43.0' \
		'docformatter>=1.7.8' \
		'mypy>=2.3.1' \
		'basedpyright>=1.40.1' \
		'pydoclint>=0.9.1' \
		'bandit>=1.9.4' \
		'pytest>=8' 'pytest-cov>=5' \
		'pyyaml>=6' \
		'types-PyYAML>=6'

# No-op once the toolchain is provisioned (fast path for every py-using target).
py-ready:
	@test -x $(VBIN)/ruff || $(MAKE) admission

# ---- check (verification gate) ------------------------------------------- #
# Mirrors the reference `check-back` target: format-diff, lint, types, security.
# All four sub-checks must pass for the gate to be green.

.PHONY: check check-py check-shell check-containerfile check-yaml check-shared

check: check-py check-shell check-containerfile check-yaml check-shared

check-py: py-ready
	$(VBIN)/yapf --diff --recursive $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/docformatter --check --diff --recursive $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/ruff check $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/mypy --explicit-package-bases $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/basedpyright $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/pydoclint $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/bandit -q -r $(PYTHON_SRCS) $(PYTHON_TESTS) --severity-level medium

check-shell:
	@command -v shellcheck >/dev/null 2>&1 || { echo "shellcheck not found — apt install shellcheck" >&2; exit 1; }
	shellcheck $(SHELL_SRCS)
	shellcheck --shell=sh $(POSTINST_SRCS)
	@command -v shfmt >/dev/null 2>&1 || { echo "shfmt not found — apt install shfmt" >&2; exit 1; }
	shfmt -d $(SHFMT_FLAGS) $(SHELL_SRCS)
	shfmt -d $(SHFMT_FLAGS) -ln posix $(POSTINST_SRCS)

# hadolint: the local binary when installed, else the upstream container image
# through podman/docker (repo mounted read-only; .hadolint.yaml is read from
# the working directory). Neither available is a hard error, never a skip.
HADOLINT_IMAGE ?= ghcr.io/hadolint/hadolint:latest-alpine

check-containerfile:
	@if command -v hadolint >/dev/null 2>&1; then \
	  hadolint $(CONTAINERFILES); \
	elif engine=$$(command -v podman || command -v docker); then \
	  "$$engine" run --rm -v "$$PWD:/work:ro" -w /work $(HADOLINT_IMAGE) hadolint $(CONTAINERFILES); \
	else \
	  echo "hadolint not found and no podman/docker — apt install hadolint" >&2; exit 1; \
	fi

check-yaml:
	@command -v yamllint >/dev/null 2>&1 || { echo "yamllint not found — pip install yamllint" >&2; exit 1; }
	yamllint $(YAML_SRCS)

# Fetch or refresh the shared DaemonCores-CI checkout (untracked, see .gitignore).
.PHONY: ci-repo

ci-repo:
	@mkdir -p "$(dir $(CI_REPO))"
	if [ -L docs ] && [ ! -e docs/ ]; then \
	  git clone --depth 1 --quiet "$(WIKI_URL)" "$(WIKI_DIR)" \
	    || { echo "cannot fetch the docs wiki: set WIKI_DIR" >&2; exit 1; }; \
	fi
	if [ ! -d "$(CI_REPO)/scripts" ]; then \
	  git clone --depth 1 --quiet "$(CI_REPO_URL)" "$(CI_REPO)" \
	    || { echo "cannot fetch DaemonCores-CI: set CI_REPO" >&2; exit 1; }; \
	elif [ -z "$${CI:-}" ] && [ -d "$(CI_REPO)/.git" ]; then \
	  git -C "$(CI_REPO)" pull --ff-only --quiet 2>/dev/null \
	    || echo "warning: DaemonCores-CI not refreshed (offline?)" >&2; \
	fi

# Shared gates from DaemonCores-CI (the same ones every repository runs).
check-shared: py-ready ci-repo
	$(VBIN)/python $(CI_REPO)/scripts/check_docstrings.py --root .
	$(VBIN)/python $(CI_REPO)/scripts/check_tests_manifest.py --root .
	$(VBIN)/python $(CI_REPO)/scripts/check_build_context.py --root .

# ---- lint (alias for check, for discoverability) -------------------------- #

.PHONY: lint lint-shell lint-containerfile lint-yaml lint-python

lint: check
lint-shell: check-shell
lint-containerfile: check-containerfile
lint-yaml: check-yaml
lint-python: check-py

# ---- format --------------------------------------------------------------- #

.PHONY: format format-shell format-python

format: format-python format-shell

# Auto-format the Python code (yapf + docformatter + ruff --fix).
# Mirrors the reference `format` target (without the frontend half).
format-python: py-ready
	$(VBIN)/ruff check --fix --exit-zero $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/yapf --in-place --recursive $(PYTHON_SRCS) $(PYTHON_TESTS)
	$(VBIN)/docformatter --in-place --recursive $(PYTHON_SRCS) $(PYTHON_TESTS) || [ $$? -eq 3 ]

format-shell:
	@command -v shfmt >/dev/null 2>&1 || { echo "shfmt not found — apt install shfmt" >&2; exit 1; }
	shfmt -w $(SHFMT_FLAGS) $(SHELL_SRCS)
	shfmt -w $(SHFMT_FLAGS) -ln posix $(POSTINST_SRCS)

# ---- test (local smoke checks — no container needed) ---------------------- #
# Mirrors docs/testing-quality.md § Smoke checks.

.PHONY: test test-unit

# Unit and static integration tests (pytest).
test-unit: py-ready
	$(VBIN)/pytest -q tests/unit tests/integration

test: py-ready ci-repo test-unit
	@# 1. Every runtime test has a diag (the shared manifest checker also
	@#    understands the categories block, which a name/diag count does not).
	$(VBIN)/python $(CI_REPO)/scripts/check_tests_manifest.py --root .
	@echo "OK  test manifest integrity"
	@# 2. Syntax-check the installer recipe generator.
	python3 -m py_compile $(PYTHON_SRCS)
	@echo "OK  gen-recipe.py syntax"
	@# 3. Ruff lint gate.
	$(VBIN)/ruff check $(PYTHON_SRCS)
	@echo "OK  ruff"
	@# 4. Warn when bootc-debs-builder inputs changed without a sources/env update.
	@if git diff --name-only 2>/dev/null | grep -q 'workflows/bootc-debs-builder/'; then \
	   echo "INFO: bootc-debs-builder files modified — confirm sources/env declared in packages.yml"; \
	 fi

# ---- docs (KT-2) --------------------------------------------------------- #
# Generates docs/reference/ from the Python docstrings and the shell header
# comments. `docs-check` fails when the committed pages are stale (CI gate).
# Unlike the reference, ast + regex replace pydoc-markdown: the file names
# contain hyphens, which pydoc-markdown cannot import.

.PHONY: docs docs-check

docs: py-ready ci-repo
	$(VBIN)/python $(CI_REPO)/scripts/gen_docs.py --root .

docs-check: py-ready ci-repo
	$(VBIN)/python $(CI_REPO)/scripts/gen_docs.py --root . --check
	$(VBIN)/python $(CI_REPO)/scripts/check_docs.py --root .

# ---- build ---------------------------------------------------------------- #

.PHONY: build-base build

# The shared base every image is built on; local only, never pushed.
build-base:
	podman build --format docker \
	  -f Containerfile.base -t localhost/debian-bootc-base:latest .

build: build-base
	podman build --format docker \
	  -f Containerfile -t debian-bootc:local .

# ---- end-to-end boot test (needs podman, sudo, /dev/kvm; Debian/Ubuntu host) - #

.PHONY: e2e

# Usage: make e2e IMAGE=debian-bootc:local [ARCH=amd64]
e2e: ci-repo
	CI_REPO="$(abspath $(CI_REPO))" ROOT="$(CURDIR)" $(CI_REPO)/scripts/e2e-local.sh "$(IMAGE)" "$(or $(ARCH),amd64)"

# ---- help ----------------------------------------------------------------- #

.PHONY: help all hooks

all: check test

# Point core.hooksPath at the committed hooks so `make hooks` is the one-time
# setup after a clone; .githooks/pre-commit runs the same docs gate as CI.
hooks:
	git config core.hooksPath .githooks

help:
	@echo "Targets:"
	@echo "  make admission            — install Python lint/type/security tools into .venv"
	@echo "  make check                — full gate: yapf + docformatter + ruff + mypy +"
	@echo "                              basedpyright + pydoclint + bandit + shellcheck +"
	@echo "                              hadolint + yamllint"
	@echo "  make check-py             — Python gate only"
	@echo "  make check-shell          — shellcheck only"
	@echo "  make check-containerfile  — hadolint only"
	@echo "  make check-yaml           — yamllint only"
	@echo "  make lint                 — alias for check"
	@echo "  make format               — yapf + docformatter + ruff --fix + shfmt"
	@echo "  make test                 — local smoke checks (no container needed)"
	@echo "  make e2e IMAGE=<ref>      — boot-test a local image like CI (needs /dev/kvm)"
	@echo "  make build                — podman build (amd64 host, full image)"
	@echo "  make docs                 — doc generation (KT-2, not yet implemented)"
	@echo "  make hooks                — enable the committed git hooks (.githooks)"

# Gate "tests" stage (tk gate): the shared CI checkout the manifest tests read,
# then every Python test at 100% coverage, then the Go modules that carry a
# go.mod (the Go overlays without one are only built inside the upstream trees).
# Go file sets. A Go module carries a go.mod; a Go file with no module in
# this repository is an overlay copied over its upstream tree at build time
# (workflows/bootc-debs-builder/packages.yml, deb_src_overlay).
GO_MODULES := $(shell git ls-files '*go.mod')
GO_SRCS := $(shell git ls-files '*.go')

# Gate "lint/go" stage: gofmt must be clean on every tracked Go file (modules
# and overlays alike, gofmt needs no module) and every Go module must pass
# go vet. A missing toolchain fails the stage, it never skips it.
.PHONY: gate-lint-go
gate-lint-go:
	@command -v go >/dev/null 2>&1 || { echo "go toolchain not found — install golang" >&2; exit 1; }
	@if [ -n "$(GO_SRCS)" ]; then \
	  out=$$(gofmt -l $(GO_SRCS)); \
	  if [ -n "$$out" ]; then echo "gofmt diff (run gofmt -w):" >&2; echo "$$out" >&2; exit 1; fi; \
	  echo "OK  gofmt over $(words $(GO_SRCS)) Go file(s)"; \
	fi
	@for mod in $(GO_MODULES); do \
	  d="$$(dirname "$$mod")"; echo "go vet $$d"; (cd "$$d" && go vet ./...) || exit 1; \
	done
	@if [ -z "$(GO_MODULES)" ]; then \
	  echo "INFO: no go.mod in this repository: the Go files above are overlays" \
	       "compiled only inside their upstream tree (packages.yml); gofmt checked" \
	       "them, go vet cannot run without a module"; \
	fi

# Gate "tests/go" stage: the tests of every Go module. With no module the
# overlays are compiled, never tested, inside their upstream tree: the stage
# says so by name instead of pretending a suite ran.
.PHONY: gate-tests-go
ifeq ($(strip $(GO_MODULES)),)
gate-tests-go:
	@echo "OK  no Go module in this repository: $(words $(GO_SRCS)) overlay file(s) are"
	@echo "    compiled inside their upstream tree (packages.yml); nothing to test here"
else
gate-tests-go:
	@command -v go >/dev/null 2>&1 || { echo "go toolchain not found — install golang" >&2; exit 1; }
	@for mod in $(GO_MODULES); do \
	  (cd "$$(dirname "$$mod")" && go test -cover ./...) || exit 1; \
	done
endif

.PHONY: gate-tests
gate-tests: py-ready ci-repo siblings gate-tests-go
	$(VBIN)/pytest -q --cov --cov-report=term-missing tests

# Gate "types" stage (tk gate): basedpyright resolves imports through the
# project .venv (pyproject venvPath), which py-ready provisions on a bare runner.
.PHONY: gate-types
gate-types: py-ready
	$(VBIN)/basedpyright
	$(VBIN)/mypy --exclude '(^|/)[.]tk/' .

# Sibling repositories the cross-repo parity tests read (a bare runner has none;
# an existing local checkout is kept as is).
SIBLINGS ?= DaemonCores-CI DaemonCores-VE DaemonCores-VE.wiki proxmox-ve-bootc
SIBLINGS_URL ?= https://github.com/DaemonCores
.PHONY: siblings
siblings:
	@for repo in $(SIBLINGS); do \
	  [ -d "../$$repo" ] || git clone --depth 1 --quiet "$(SIBLINGS_URL)/$$repo.git" "../$$repo" \
	    || { echo "cannot fetch $$repo" >&2; exit 1; }; \
	done
