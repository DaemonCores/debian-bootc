#####################################################################################
# Standard image, built on Containerfile.base (Debian trixie, not pinned for auto
# security update, with the SSL prerequisites and the trusted bootc APT repository).
# The CI builds the base once per job and passes it as BASE_IMAGE; it never pushes it.
#####################################################################################
ARG BASE_IMAGE=localhost/debian-bootc-base:latest
FROM ${BASE_IMAGE}
# The shell is inherited from the base; repeated so the linter and the reader see it.
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
# Product display name, injected by the CI from the repo name (dashes -> spaces).
# The BASE is neutral: this product layer alone brands itself. bootc-finalize
# reads /usr/lib/bootc/product-name for the UEFI boot-entry label; empty falls
# back to /etc/os-release NAME.
ARG PRODUCT_NAME=""
RUN if [ -n "${PRODUCT_NAME}" ]; then \
        install -d /usr/lib/bootc \
        && printf '%s' "${PRODUCT_NAME}" > /usr/lib/bootc/product-name; \
    fi

LABEL org.opencontainers.image.title="Debian Trixie bootc"
LABEL org.opencontainers.image.description="Debian 13 Trixie bootable bootc/ostree container image, signed with cosign."
# Asks the CI for two arm64 kernels (docs/Handoff-Decisions.md, "Two arm64 kernels"): the
# plain tag is built on the 4 KB kernel, which every arm64 board runs, and a
# second opt-in arm64-only image tagged `<tag>-16k` carries the 16 KB kernel
# for Raspberry Pi 5 and RK3588.
LABEL org.daemoncores.arm64-16k-image="true"
# Module-signature enforcement is NOT an image property: one kernel per
# (arch, page size) is built with MODULE_SIG_FORCE off, and the bootc-installer
# writes `module.sig_enforce=1` as an install karg (default on, switch in the
# GPU/security step). Secure Boot and the EFI signatures are identical here.


# -----------------------------------------------------------------------------
# Phase 3: Install the package set, kernel excluded (arch-conditional via ARG)
# -----------------------------------------------------------------------------
# The kernel is NOT in this list: it is installed by the next RUN, in a layer of
# its own so every image of a Containerfile shares the layers before it.
# The standard image adds the same per-arch driver modules (linux-modules-*, see the
# block after this RUN) so its hardware support does not shrink. Debian's own
# linux-image-${ARCH} is not installed: a second /usr/lib/modules/<kver>/ fails bootc lint.
# linux-headers is NOT installed: it was never published to the custom apt repo
# and Debian's linux-headers-${ARCH} would create a spurious /usr/lib/modules/<kver>/build.
# Recommends are NOT installed (--no-install-recommends): they pulled a mail
# server (exim4), cron, buildah, criu and ~100 other packages into the image.
# The trailing block of the list below keeps, on purpose, the recommends the OS
# needs: hardware firmware (* pulled by firmware-linux-free/misc-nonfree),
# console and ssh usability (console-common ncurses-term psmisc
# linux-sysctl-defaults). The SHARED socle (bootc, ostree,
# composefs, skopeo, podman + its rootless stack, the bootc install tools
# parted/fdisk/dosfstools, the dracut stack cryptsetup/systemd-cryptsetup/
# kpartx/mdadm/zstd, and the login/console/systemd PAM stack) moved UP into
# Containerfile.base, so every image (including a PVE one) carries it for free.
# Derived with apt-get -s for both
# architectures, see docs/tech-debt/TD-20261018-full-image-install-recommends.md.
# The architecture specific recommends are installed in the per-arch block at
# the end of this RUN: x86 GPU firmware on amd64; efibootmgr and the U-Boot
# tooling (libubootenv-tool, device-tree-compiler) on arm64.
# Target architecture: amd64 (x86_64) default; CI overrides to arm64 via --build-arg ARCH=arm64.
ARG ARCH=amd64
# Boot profile, kept for CI compatibility (`LABEL org.daemoncores.boot-profile`,
# generic when absent): the CI still derives BOOT_PKG and APT_HOLD_PKG from it.
# Both arm64 profiles now ship the SAME dual boot stack, because the bootloader
# is no longer baked per-variant: it is auto-detected at install time
# (UEFI → bootupd installs the Fedora GRUB, U-Boot boards → `--bootloader none`
# and the board's U-Boot firmware serves /boot).
ARG BOOT_PROFILE=generic
# Boot stack chosen by the CI from the architecture and the boot profile:
# grub-efi-amd64-signed (amd64), grub-efi-arm64-signed (arm64 generic) or
# u-boot-tools (arm64 embedded). The image completes the stack itself (the RUN
# after the package list): every arm64 image ends up with GRUB + bootupd +
# u-boot-tools, whatever the profile.
ARG BOOT_PKG=grub-efi-amd64-signed
# Firmware packages: x86_64 includes microcode + full firmware; arm64 drops microcode.
ARG FIRMWARE_PKGS="intel-microcode amd64-microcode firmware-linux-free firmware-linux firmware-misc-nonfree"
# Package(s) to hold from auto-upgrade: the GRUB package of the profile; empty for
# the arm64 embedded profile (no GRUB).
ARG APT_HOLD_PKG=grub-efi-amd64-signed
# Fingerprint of the custom APT repository content for this architecture, kernels and
# device modules excluded (see KERNEL_DEBS_HASH), set by the CI.
# Declared before the first layer installing from it: a changed value re-runs those
# layers, so a rebuilt package is picked up even when its version string is unchanged.
ARG DEBS_HASH=none
RUN apt update \
    && apt install -y --no-install-recommends \
        git \
        curl \
        ${FIRMWARE_PKGS} \
        adduser \
        sudo \
        locales \
        console-setup \
        console-data \
        bash-completion \
        less \
        man-db \
        nano \
        iproute2 \
        groff-base \
        manpages \
        systemd-timesyncd \
        util-linux-extra \
        btrfs-progs \
        file \
        traceroute \
        lsof \
        bzip2 \
        xz-utils \
        apt-listchanges \
        bind9-host \
        bind9-dnsutils \
        perl \
        media-types \
        liblockfile-bin \
        openssh-server \
        openssh-client \
        reportbug \
        debian-faq \
        krb5-locales \
        inetutils-telnet \
        netcat-traditional \
        doc-debian \
        dbus \
        ifupdown2 \
        openresolv \
        isc-dhcp-client \
        wpasupplicant \
        ${BOOT_PKG} \
        firmware-ath9k-htc \
        firmware-carl9170 \
        firmware-mediatek \
    && { [ -z "${APT_HOLD_PKG}" ] || apt-mark hold "${APT_HOLD_PKG}"; } \
    && apt update \
    && if [ "${ARCH}" = "amd64" ]; then \
        apt install -y --no-install-recommends \
            firmware-intel-graphics \
            firmware-intel-misc \
            firmware-nvidia-graphics; \
    else \
        apt install -y --no-install-recommends \
            efibootmgr \
            libubootenv-tool \
            device-tree-compiler; \
    fi \
    # Bootloader of the image, auto-detected at install, never baked per
    # variant: every arm64 (and amd64) image ships bootupd next to the GRUB
    # package, and arm64 also carries the U-Boot tooling. At install the
    # installer detects the firmware: UEFI → bootupd installs GRUB from the
    # image, U-Boot boards → fisherman passes --bootloader none and the
    # board's U-Boot firmware serves /boot.
    && apt update \
    && apt install -y --no-install-recommends bootupd \
    && if [ "${ARCH}" = arm64 ]; then \
        # The apt lists are wiped after every dpkg run (the 99-apt-clean
        # policy of the preinstall dir), so this run refreshes them itself:
        # without it the lists gone with the bootupd install left u-boot-tools
        # with no candidate (run 41609057130, the last arm64 failure).
        apt update \
        && apt install -y --no-install-recommends \
            grub-efi-arm64-signed u-boot-tools \
        && apt-mark hold grub-efi-arm64-signed; \
    fi

# -----------------------------------------------------------------------------
# Phase 4: ostree filesystem migration
# -----------------------------------------------------------------------------
# bootc/ostree requires /home, /root, /mnt, /srv, /opt as symlinks into /var so the
# read-only /usr tree can be swapped atomically while mutable state persists in /var.
# The scripts shared by the images ship in src/basepostinstall.
COPY ./src/debianpostinstall /
COPY ./src/basepostinstall /
RUN /usr/libexec/debian-bootc/ostree-layout && rm -f /etc/ssh/ssh_host_* \
    && systemctl enable networkd-resolvconf.service networkd-resolvconf.path

#####################################################################################
# GPU stack — every open vendor stack, both usages
#####################################################################################
# Placed BEFORE the kernel layer: the user-space does not depend on the kernel,
# so every image of a Containerfile shares this layer.
# The image carries the open drivers of EVERY vendor (AMD, Intel, NVIDIA via
# nouveau) for the display (gaming) and compute (ia) usages. What differs
# between the usages is the BUILD of the open stack, not its content: the plan debs
# gpu-userspace-<profile>-<level> are Mesa compiled in CI from source with every
# Gallium/Vulkan driver, once per profile (gaming, ia) and per CPU level
# (x64v1 baseline, x64v2/x64v3 as glibc-hwcaps libraries that ld.so prefers on a
# CPU supporting them; generic on arm64). Each profile lives under its own
# /usr/lib/dc-gpu/<profile> prefix, inert until `dc-gpu` activates it; the
# profile is chosen at install by the bootc-installer and changed later with
# `dc-gpu set gaming|ia|auto` (GPU-VARIANTS.md). Kernel side: the in-tree
# drivers (amdgpu, nouveau, i915/xe) are =m, so nothing compiles on the target.
# The NVIDIA proprietary stack (user-space from NVIDIA's own signed repository —
# never one of our debs, owner 05/11 19:3x — plus the NVIDIA OPEN kernel modules
# fused inside the gpu set deb) is binary-only and license-gated: it is NOT an
# image of its own here — the installer derives it at install time from this one
# (gpu-set-stage.py, the signed NVIDIA repo + the gpu-*-nvidia module set debs,
# after EULA).
# Installed from Debian instead (not recompilable here):
#   common   Vulkan loader, glvnd dispatch libraries, vulkan/VA-API/OpenCL
#            tools, non-free firmware
#   AMD      graphics firmware, ROCm OpenCL/HIP runtime and tools (no source
#            build of ROCm yet)
#   Intel    graphics firmware, VA-API media driver, Level Zero loader (no
#            source build of the compute runtime yet)
# The loader of each stack (Vulkan/OpenCL ICDs, glvnd) picks the vendor per
# GPU at run time, so multi-GPU machines use several at once.
ARG GPU_COMMON_PKGS="libvulkan1 vulkan-tools vainfo clinfo libgl1 libegl1 libgles2 firmware-misc-nonfree"
ARG GPU_AMD_PKGS="firmware-amd-graphics rocm-opencl-icd rocminfo rocm-smi libamdhip64-5"
ARG GPU_INTEL_PKGS="firmware-intel-graphics intel-media-va-driver-non-free libze1"
# Intel's media driver and Level Zero loader exist for the architectures listed
# here only; on any other architecture the Intel stack is skipped, loudly.
ARG GPU_INTEL_ARCHES="amd64"
# The pattern matches every gpu-userspace deb the plan built for this
# architecture (profiles and levels come from the manifest, not from here).
# GÉNÉRIQUE = POUBELLE (owner 05/11 19:2x): no generic arm64 build exists —
# the arm64 leg installs the Debian user-space packages only, the CI
# userspace debs are amd64-only and the pattern is skipped elsewhere.
# Nothing is active until dc-gpu-apply.service runs `dc-gpu apply` at boot, which
# activates the stored profile (`auto` when the installer recorded none).
RUN apt-get update \
    && set -- ${GPU_COMMON_PKGS} ${GPU_AMD_PKGS} \
    && case "$(dpkg --print-architecture)" in \
         amd64) set -- "$@" 'gpu-userspace-*' ;; \
         *) echo "no CI gpu-userspace deb for this arch (generic retired): Debian packages only" ;; \
       esac \
    && arch=$(dpkg --print-architecture) \
    && case " ${GPU_INTEL_ARCHES} " in \
         *" ${arch} "*) set -- "$@" ${GPU_INTEL_PKGS} ;; \
         *) echo "Intel GPU packages are not available for ${arch}: skipped" ;; \
       esac \
    && apt-get install -y --no-install-recommends "$@"

# -----------------------------------------------------------------------------
# Phase 3.1: Kernel and its device modules
# -----------------------------------------------------------------------------
# The kernel is the last heavy layer: the project kernel
# (linux-image-<profile>-<flavour>, versionless, built from kernel.org) is installed
# through the virtual name its deb PROVIDES,
# linux-image-minimal-<profile>-<flavour> (no arch: the APT channels are per-arch; the kernel estate rename
# made every name profile-aware: no flat linux-image-*-<arch> name remains).
# The profile of an image is ALWAYS ia (kernel doctrine: images are generic,
# gaming is only a moduleset deb on top; VM is a PVE-host kernel).
ARG KERNEL_VARIANT=minimal
ARG KERNEL_PROFILE=ia
# arm64 only. The arm64 distribution ships three flavours because the page
# size is a compile-time choice (docs/Handoff-Decisions.md, "Two arm64
# kernels" + the profile rename): the 4 KB kernel (KERNEL_SUFFIX empty,
# flavour armv8.0, the plain tag) for every arm64 board, the 16 KB kernel
# (KERNEL_SUFFIX `-16k`, flavour armv8.2-lse, opt-in) for recent hardware. KERNEL_SUFFIX selects the
# flavour (there is no unsigned twin) and ARM_DEVICES lists the device
# module packages that kernel serves. The CI passes the suffix per image;
# the defaults build the 4 KB one. amd64 always x64v1 (the compat floor of
# the flavour matrix). An explicit KERNEL_FLAVOUR (optional) overrides both.
ARG KERNEL_FLAVOUR=""
ARG ARM_DEVICES="rpi3 rpi4"
ARG KERNEL_SUFFIX=""
# Fingerprint of the kernel and device-module debs only, set by the CI. Declared here, not
# with DEBS_HASH, so a kernel rebuild re-runs this layer without re-running the heavy
# package layer above.
ARG KERNEL_DEBS_HASH=none
# The apt lists are wiped after every dpkg run (src/debianpreinstall/etc/apt/apt.conf.d/99-apt-clean),
# so this layer refreshes them itself, then installs the kernel and the device modules in one
# transaction.
RUN apt update \
    && set -- \
    && _arch=$(dpkg --print-architecture) \
    && if [ "${_arch}" != "amd64" ]; then \
        for _d in ${ARM_DEVICES}; do set -- "$@" "linux-modules-${_d}"; done; \
    fi \
    && case "${_arch}" in \
        amd64) _flavour=${KERNEL_FLAVOUR:-x64v1} ;; \
        arm64) case "${KERNEL_SUFFIX}" in \
            -16k*) _flavour=${KERNEL_FLAVOUR:-armv8.2-lse} ;; \
            '') _flavour=${KERNEL_FLAVOUR:-armv8.0} ;; \
            *) echo "unsupported KERNEL_SUFFIX '${KERNEL_SUFFIX}' for arm64" >&2; exit 1 ;; \
        esac ;; \
        *) echo "unsupported arch '${_arch}' for the image kernel" >&2; exit 1 ;; \
    esac \
    && apt install -y --no-install-recommends \
        linux-image-${KERNEL_VARIANT}-${KERNEL_PROFILE}-${_flavour} "$@"

# Host-side signature enforcement. The pipeline passes the repository's cosign
# public key and the image reference; both are empty until the key exists, in
# which case no policy is shipped (see src/basepostinstall).
ARG IMAGE_REF=""
ARG COSIGN_PUBKEY_B64=""
RUN /usr/libexec/debian-bootc/install-signature-policy "${IMAGE_REF}" "${COSIGN_PUBKEY_B64}"

# bootc images are updated in-place via ostree; no runtime healthcheck applies.
HEALTHCHECK NONE

# -----------------------------------------------------------------------------
# Phase 9: Version stamp — the aleph install metadata
# -----------------------------------------------------------------------------
# bootc install writes /sysroot/.bootc-aleph.json from the OCI metadata, and
# Debian's bootupd unit (bootupctl 0.3.x) parses it with a STRICT string schema:
# with these labels absent both fields are null and bootloader-update.service
# fails on EVERY boot (replayed and confirmed on 2026-10-30; see GPU-Support).
# The CI passes the build-arg (tag + sha); the label layers stay after every
# content layer so stamping never invalidates the build cache.
ARG IMAGE_VERSION=unversioned
ARG IMAGE_CREATED=2026-10-30T00:00:00Z
LABEL org.opencontainers.image.version="${IMAGE_VERSION}"
LABEL org.opencontainers.image.created="${IMAGE_CREATED}"

# Calibrated boot-timeout harness tick: rebuild for a proof run of the boot-test calibration (image-test lib.sh a732787).
