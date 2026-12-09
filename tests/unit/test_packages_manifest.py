"""Static consistency checks of the ``packages.yml`` manifest."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.documents import (
    YamlValue,
    load_json,
    load_yaml,
    mapping,
    sequence,
    text,
)

MANIFEST = (
    Path(__file__).resolve().parents[2] / 'workflows' / 'bootc-debs-builder' /
    'packages.yml'
)
GRUB_PINS = ('GRUB_VER', 'GRUB_FEDORA_BRANCH', 'GRUB_PINNED_COMMIT')
GRUB_PACKAGES = ('grub-efi-amd64-signed', 'grub-efi-arm64-signed')
REPO = Path(__file__).resolve().parents[2]


def _packages() -> dict[str, dict[str, YamlValue]]:
    """Load the manifest entries keyed by package name.

    Returns:
        The ``packages.yml`` entries indexed by their ``name``.
    """
    data = mapping(load_yaml(MANIFEST.read_text()))
    return {
        text(mapping(entry)['name']): mapping(entry)
        for entry in sequence(data['packages'])
    }


def _variants(name: str) -> dict[str, dict[str, YamlValue]]:
    """Return the ``variants`` mapping of a manifest template.

    Args:
        name: Name of a package entry that declares ``variants``.

    Returns:
        The variant overrides keyed by variant key.
    """
    return {
        key: mapping(value)
        for key, value in mapping(_packages()[name]['variants']).items()
    }


def _deps(variant: dict[str, YamlValue]) -> list[str]:
    """Return the dependency list of a manifest variant.

    Args:
        variant: One entry of a ``variants`` mapping.

    Returns:
        The package names it depends on.
    """
    return [text(dep) for dep in sequence(variant['deps'])]


def _when(variant: dict[str, YamlValue]) -> dict[str, YamlValue]:
    """Return the ``when`` condition of a manifest variant.

    Args:
        variant: One entry of a ``variants`` mapping.

    Returns:
        The condition mapping, empty when the variant has none.
    """
    raw = variant.get('when')
    return mapping(raw) if raw else {}


def test_grub_entries_follow_the_fedora_mainline() -> None:
    """Both GRUB entries track the rhboot/grub2 head and pin nothing."""
    packages = _packages()
    for name in GRUB_PACKAGES:
        entry = packages[name]
        assert mapping(entry['track'])['GRUB_COMMIT'] == {
            'repo': 'rhboot/grub2',
            'head': True
        }, name
        for pin in GRUB_PINS:
            assert pin not in mapping(entry.get('env', {})), (name, pin)


def test_custom_kernel_does_not_masquerade_as_debian() -> None:
    """The profile kernels own their name; Provides stay the minimal one."""
    build = text(_packages()['linux-image-profile']['build'])
    lines = build.splitlines()
    kept = '\n'.join(ln for ln in lines if not ln.lstrip().startswith('#'))
    assert 'Package: ${KERNEL_PKG}/' in kept
    assert 'KERNEL_PKG="linux-image${KERNEL_SUFFIX}"' in kept
    assert 'linux-image-minimal' in kept
    assert 'Conflicts' in kept
    assert 'Replaces' in kept
    assert 'linux-image-stock' not in kept
    assert 'linux-image-${DEB_ARCH}, linux-image-' not in kept


def test_image_installs_the_project_kernel() -> None:
    """Containerfile installs the single project kernel."""
    root = MANIFEST.parents[2]
    # The estate rename made every name profile-aware: the deb is installed
    # through the virtual name linux-image-minimal-<profile>-<flavour>
    # (flavour resolved in the RUN shell; suffix -16k selects armv8.2-lse).
    kernel = 'linux-image-${KERNEL_VARIANT}-${KERNEL_PROFILE}-${_flavour}'
    for name in ('Containerfile', ):
        content = (root / name).read_text()
        install = [
            ln for ln in content.splitlines()
            if not ln.lstrip().startswith('#')
        ]
        assert any(kernel in ln for ln in install), name
        assert 'ARG KERNEL_VARIANT=minimal' in content, name
        assert 'ARG KERNEL_PROFILE=ia' in content, name
        assert not any('linux-image-${ARCH}' in ln for ln in install), name


def _install_lines(content: str) -> list[str]:
    """Return the non-comment lines of a Containerfile.

    Args:
        content: Containerfile content.

    Returns:
        Every line that is not a comment.
    """
    return [
        ln for ln in content.splitlines() if not ln.lstrip().startswith('#')
    ]


def test_image_installs_no_nvidia_or_foreign_arch_modules() -> None:
    """The standard image lists only the per-arch hardware modules.

    The NVIDIA open modules (`linux-modules-nvidia`) belong to the derived
    NVIDIA image at install only.
    """
    root = MANIFEST.parents[2]
    modules: dict[str, set[str]] = {}
    for name in ('Containerfile', ):
        modules[name] = {
            tok
            for ln in _install_lines((root / name).read_text())
            for tok in ln.replace(';', ' ').replace('\\', ' ').split()
            if tok.startswith('linux-modules-')
        }
    assert 'linux-modules-nvidia' not in modules['Containerfile']
    assert not any(
        'x86' in tok or 'modules-arm' in tok for tok in modules['Containerfile']
    ), modules


def test_nvidia_stack_is_not_a_hosted_image() -> None:
    """The proprietary stack lives in the derived lane, not a Containerfile."""
    root = MANIFEST.parents[2]
    standard = '\n'.join(_install_lines((root / 'Containerfile').read_text()))
    for token in ('linux-modules-nvidia', 'nvidia-driver-libs', 'libcuda1'):
        assert token not in standard, token
    # The separate NVIDIA image is retired (owner 03/11): the derived lane at
    # install replaces it. Nobody may recreate the hosted-image Containerfile.
    assert not (root / 'Containerfile.nvidia').exists()
    # The derived build carries the stack instead: the userspace list of
    # gpu-set-stage.py plus the FUSED set deb pinning (the NVIDIA release
    # rides the sibling set version's +r1nv suffix), behind the EULA label.
    script = 'src/buildisopreinstall/usr/libexec/debian-bootc/gpu-set-stage.py'
    stage = (root / script).read_text()
    assert 'nvidia-driver-libs' in stage
    assert 'libcuda1' in stage
    assert '+r1nv' in stage
    assert 'oset' in stage
    assert 'LABEL org.daemoncores.requires-eula="nvidia"' in stage


def test_standard_image_keeps_the_login_stack() -> None:
    """The login and console packages are installed on the image's tree.

    They live in the shared socle of Containerfile.base: asserting over the base
    as well is enough, the standard image inherits whatever layer of the chain
    installs them.
    """
    root = MANIFEST.parents[2]
    content = (root / 'Containerfile').read_text()
    base = (root / 'Containerfile.base').read_text()
    for pkg in (
        'systemd-sysv', 'libpam-systemd', 'dbus-user-session', 'kbd',
        'keyboard-configuration'
    ):
        assert pkg in content or pkg in base, pkg
    for pkg in (
        'systemd-sysv', 'libpam-systemd', 'dbus-user-session', 'kbd',
        'keyboard-configuration'
    ):
        line = f'        {pkg} \\' if pkg in content else f'        {pkg}'
        assert line in content or line in base, pkg


def test_arm64_has_a_4k_and_a_16k_kernel() -> None:
    """The page size is per ARCHITECTURE, inside the arch entries (owner 05/11).

    No separate 16k kernel entry and no generic baseline: the two profiles
    (ia, vm) x the 7 flavours (x64v1..v4 amd64, armv8.0 / armv8.2-lse /
    armv9-sve2 arm64) are the whole kernel estate. armv8.2-lse and
    armv9-sve2 default to 16 KB in-entry (Cortex-A76+ class, TLB-pressure
    gains); armv8.0 (Cortex-A53 class, no 16 KB granule) stays 4 KB
    automatically; x86 is trivially 4 KB everywhere.
    """
    entry = _packages()['linux-image-profile']
    variants = _variants('linux-image-profile')
    assert set(variants) == {
        f'{profile}-{flav}'
        for profile in ('ia', 'vm')
        for flav in (
            'x64v1', 'x64v2', 'x64v3', 'x64v4', 'armv8.0', 'armv8.2-lse',
            'armv9-sve2'
        )
    }
    # x64v4 = MANQUANT AJOUTÉ: present in BOTH profiles.
    for profile in ('ia', 'vm'):
        variant = variants[f'{profile}-x64v4']
        env = mapping(variant['env'])
        assert text(env['KERNEL_ARCH_LEVEL']) == 'x64v4'
        assert mapping(variant['when']) == {'arch': 'amd64'}
    # ENTRY-LEVEL default = 16 KB EVERYWHERE (owner 05/11 18:4x, amd64
    # included); the ONLY 4k redeclaration = the armv8.0 arch-incompatible
    # signal (no 16 KB granule); the x64 variants never redeclare a page
    # size (their fallback is architectural, x86 mainline has none).
    assert text(mapping(entry['env'])['KERNEL_PAGES']) == '16k'
    for profile in ('ia', 'vm'):
        for flav in ('armv8.2-lse', 'armv9-sve2'):
            variant = variants[f'{profile}-{flav}']
            assert 'KERNEL_PAGES' not in mapping(variant['env']
                                                 ), (f'{profile}-{flav}')
            assert mapping(variant['when']) == {'arch': 'arm64'}
        variant = variants[f'{profile}-armv8.0']
        env = mapping(variant['env'])
        assert text(env['KERNEL_PAGES']) == '4k'
        assert mapping(variant['when']) == {'arch': 'arm64'}
        for flav in ('x64v1', 'x64v2', 'x64v3', 'x64v4'):
            assert 'KERNEL_PAGES' not in mapping(
                variants[f'{profile}-{flav}']['env']
            )
    assert 'when' not in entry
    root = (
        MANIFEST.parents[2].parent / 'DaemonCores-CI' / 'build-deb' /
        'kernel-shared' / 'pages'
    )
    if not root.is_dir():
        return
    assert 'CONFIG_ARM64_4K_PAGES=y' in (root / '4k').read_text()
    assert 'CONFIG_ARM64_16K_PAGES=y' in (root / '16k').read_text()
    assert 'CONFIG_LOCALVERSION="-16k"' in (root / '16k').read_text()


def test_each_kernel_variant_publishes_its_headers() -> None:
    """Every profile kernel deb-glob also lists the republished headers deb.

    The republish block writes a profile-prefixed ``linux-
    headers-<profile>-<flavour>`` deb next to the image deb; if the variant's
    deb-glob did not carry it, the deb was never recorded in hashes.json — the
    end-of-run prune dropped it from the APT index and the cache restored a
    headers-less set on every later hit, breaking the zfs-module-pve lane ('no
    linux-headers for flavour x64v3 in the APT index', run 42899558906).
    """
    entry = _packages()['linux-image-profile']
    for key, variant in _variants('linux-image-profile').items():
        profile, flav = key.split('-', 1)
        glob = text(variant['deb-glob'])
        assert glob == (
            f'linux-image-common-{profile}-{flav}_* '
            f'linux-headers-{profile}-{flav}_*'
        ), (key, glob)
    # The entry-level glob covers the same two families, never a bare
    # linux-headers-<KVER> that would collide with sibling profiles in the
    # pool (the run-41794169405 class).
    entry_glob = text(entry['deb-glob'])
    assert 'linux-image-common-*' in entry_glob
    assert 'linux-headers-*' in entry_glob
    assert 'HEADERS_GLOB_VER' in mapping(entry['env']), (
        'the bump env must stay: the deb-glob is not a hash input, without it '
        'the cached headers-less entries are served forever'
    )
    build = text(entry['build'])
    assert (
        "HEADERS_DEB=$(find /tmp -maxdepth 1 -name 'linux-headers-*.deb'"
        in build
    ), 'the silent republish block moved — the glob relies on it'


def test_each_arm_module_follows_its_kernel() -> None:
    """Each device's kernel is picked by ARCHITECTURE class, never per device.

    A53/A72-class devices (Pi 3/4, RK3399, H616, i.MX8M, MT8183, RK356x) ride
    armv8.0 (4 KB automatically); A76-class devices (Pi 5, RK3588) ride
    armv8.2-lse (16 KB by default). No rpiN/rkM token appears in a kernel entry
    — the page size and the flavour are arch data, the device names live only in
    the module overlays.
    """
    devices = _variants('linux-modules-arm-device')
    for old in ('rpi3', 'rpi4', 'rk3399', 'h616', 'imx8m', 'mt8183', 'rk3566'):
        assert _deps(devices[old]) == ['linux-image-ia-armv8.0'], old
        assert mapping(devices[old]['env']) == {
            'KERNEL_SUFFIX': '-ia-armv8.0'
        }, old
    for recent in ('rpi5', 'rk3588'):
        assert _deps(devices[recent]) == ['linux-image-ia-armv8.2-lse'], recent
        assert mapping(devices[recent]['env']) == {
            'KERNEL_SUFFIX': '-ia-armv8.2-lse'
        }, recent
    # The kernel entries never name a device.
    kernel_entry = json.dumps(_packages()['linux-image-profile'])
    for device in (
        'rpi3', 'rpi4', 'rpi5', 'rk3588', 'rk3566', 'h616', 'imx8m', 'mt8183'
    ):
        assert device not in kernel_entry, device


def test_every_arm_family_has_a_variant_and_a_fragment() -> None:
    """Each device module variant carries its embeded <SoC>.cfg fragment.

    One fragment per SoC family, not per board: the rpi3 fragment covers
    BCM2710A1 (Pi Zero 2 W), rk3566 covers the RK356x, h616 covers the sun50i
    family. A variant without its overlay file would make the CI build fail the
    "overlay missing" check at first build. The fragments are engine data
    (DaemonCores-CI build-deb/kernel-shared/modules) — skipped when the sibling
    engine checkout is not present locally.
    """
    devices = _variants('linux-modules-arm-device')
    overlays = (
        MANIFEST.parents[2].parent / 'DaemonCores-CI' / 'build-deb' /
        'kernel-shared' / 'modules'
    )
    if not overlays.is_dir():
        return
    for device in devices:
        overlay = overlays / device
        assert overlay.is_file(), device
        fragment = overlay.read_text()
        assert 'CONFIG_' in fragment, f'{device}: fragment carries no config'
        # The built-in SoC platform core is stated in every fragment.
        assert re.search(r'^CONFIG_ARCH_\w+=y', fragment, re.M), device


def test_there_is_no_unsigned_twin_anymore() -> None:
    """L1: one kernel per (profile, flavour); enforcement is not a variant."""
    variants = _variants('linux-image-profile')
    assert not any('-nosign' in k for k in variants)
    # The enforcement is decided at install (module.sig_enforce=1 karg), so the
    # kernel itself is built without MODULE_SIG_FORCE.
    entry = _packages()['linux-image-profile']
    assert text(mapping(entry['env'])['KERNEL_SIGNING_ENFORCE']) == 'no'
    assert all(
        'unsigned-kernel' not in _when(variant) for variant in variants.values()
    )


def test_kernel_build_provides_the_signed_names() -> None:
    """The profile kernel Provides the names images and modules install by."""
    build = text(_packages()['linux-image-profile']['build'])
    assert 'linux-image-minimal${KERNEL_SUFFIX:-}' in build
    assert 'OTHER_PKG' not in build
    assert 'KERNEL_PKG="linux-image${KERNEL_SUFFIX}"' in build
    # The virtual release name is provided versioned: the module pairs
    # Depends on linux-image-<KVER> (= kernel version) on either profile.
    assert 'linux-image-%s (= %s)' in build


def test_the_installer_carries_the_enforcement_switch() -> None:
    """The bootc-installer writes module.sig_enforce=1 by default."""
    fisherman = (
        MANIFEST.parents[1] / 'bootc-debs-builder' / 'fisherman-src' /
        'fisherman' / 'internal' / 'recipe' / 'recipe.go.patch'
    ).read_text()
    assert 'module.sig_enforce=1' in fisherman


def test_the_boot_manifest_has_no_nosign_category_suffix() -> None:
    """The categories choose enforcement via kargs, not by kernel package."""
    tests = MANIFEST.parents[1] / 'tests.yml'
    content = tests.read_text()
    assert 'kargs: ["module.sig_enforce=1"]' in content
    assert '-nosign' not in content
    assert all(
        'unsigned-kernel' not in _when(variant)
        for variant in _variants('linux-image-profile').values()
    )


def test_unsigned_kernel_provides_the_signed_name_for_the_modules() -> None:
    """The profile kernel Provides the names the modules install by."""
    build = text(_packages()['linux-image-profile']['build'])
    assert 'linux-image-minimal${KERNEL_SUFFIX:-}' in build
    assert 'KERNEL_PKG="linux-image${KERNEL_SUFFIX}"' in build
    assert 'OTHER_PKG' not in build


def test_images_build_on_the_shared_base() -> None:
    """The image starts from the base and installs the kernel in its own RUN."""
    root = MANIFEST.parents[2]
    base = (root / 'Containerfile.base').read_text()
    assert 'FROM debian:trixie' in base
    assert 'KERNEL_SUFFIX' not in base
    for name in ('Containerfile', ):
        content = (root / name).read_text()
        assert 'FROM ${BASE_IMAGE}' in content, name
        assert 'FROM debian:trixie' not in content, name
        suffix = content.index('ARG KERNEL_SUFFIX')
        assert content.index(
            '        linux-image-${KERNEL_VARIANT}'
        ) > suffix, name
        assert 'bootcpreinstall' not in content, name


def _expand(arch: str) -> list[dict[str, YamlValue]]:
    """Expand the manifest variants with the shared ``expand.jq`` filter.

    Args:
        arch: Target architecture kept by the filter.

    Returns:
        The resolved package entries.
    """
    assert shutil.which('jq'), 'jq is required to expand the manifest'
    ci_repo = Path(os.environ.get('CI_REPO', str(MANIFEST.parents[2] / '.ci')))
    data = load_yaml(MANIFEST.read_text())
    done = subprocess.run(
        ['jq', '-c', '-f',
         str(ci_repo / 'manifest-expand' / 'expand.jq')],
        input=json.dumps(data),
        env=dict(os.environ, ARCH=arch),
        capture_output=True,
        text=True,
        check=True,
    )
    expanded = mapping(load_json(done.stdout))
    return [mapping(entry) for entry in sequence(expanded['packages'])]


def test_gpu_userspace_expands_to_both_profiles_at_every_level() -> None:
    """Each profile expands to one package per CPU level of its arch.

    GÉNÉRIQUE = POUBELLE (owner 05/11 19:2x): no generic variant anywhere —
    the arm64 leg carries NO gpu userspace build at all.
    """
    amd64 = {text(p['name']): p for p in _expand('amd64')}
    arm64 = {text(p['name']) for p in _expand('arm64')}
    for profile in ('gaming', 'ia'):
        for level in ('x64v1', 'x64v2', 'x64v3', 'x64v4'):
            entry = amd64[f'gpu-userspace-{profile}-{level}']
            env = mapping(entry['env'])
            assert text(env['GPU_PROFILE']) == profile
            assert text(env['GPU_LEVEL']) == level
            assert text(env['GPU_VARIANT']) == f'{profile}-{level}'
            sources = [text(src) for src in sequence(entry['sources'])]
            assert 'gpu-userspace' in sources
        assert not any(
            name.startswith(f'gpu-userspace-{profile}') for name in arm64
        ), profile
    assert not any('generic' in name for name in list(amd64) + list(arm64))


def test_gpu_userspace_lists_no_vendor_and_no_fixed_march() -> None:
    """Drivers stay on auto and the CPU level comes from the variable."""
    build = text(_packages()['gpu-userspace']['build'])
    code = '\n'.join(
        ln for ln in build.splitlines() if not ln.lstrip().startswith('#')
    )
    assert '-Dgallium-drivers=auto' in code
    assert '-Dvulkan-drivers=auto' in code
    for vendor in ('radeonsi', 'iris', 'nouveau', 'panfrost'):
        assert vendor not in code, vendor
    assert 'kernel_flavour_kcflags "${GPU_LEVEL}"' in code
    assert '-march' not in code


def test_gpu_module_sets_expand_to_the_full_flavour_matrix() -> None:
    """FUSION (owner 05/11 19:2x + 19:3x): one merged set per (set, flavour).

    gpu-ia and gpu-gaming are fused modules-only builds over the profile kernel
    (amdgpu per the DC pin, i915/xe — and the NVIDIA OPEN modules on amd64,
    inside the same deb). The -nvidia variants are the loader-policy debs on top
    of their sibling fused set. AMD64-ONLY matrix (owner 09/11): no dGPU exists
    on ARM — the arm64 expansion carries NO gpu deb at all (the rpi/rk/mt8183
    device modules stay).
    """
    expanded = {text(p['name']) for p in _expand('amd64')}
    arm64 = {text(p['name']) for p in _expand_arm64()}
    flavours = ('x64v1', 'x64v2', 'x64v3', 'x64v4')
    for sett in ('ia', 'gaming'):
        for flavour in flavours:
            assert f'gpu-{sett}-{flavour}' in expanded, (sett, flavour)
        for flavour in flavours:
            assert f'gpu-{sett}-nvidia-{flavour}' in expanded, (sett, flavour)
    # ARM64 GPU ABSENCE (owner 09/11): not one gpu package survives the arm64
    # expansion — set, loader, NVIDIA loader all absent.
    assert not {n for n in arm64 if n.startswith('gpu-')}
    set_entry = _packages()['linux-modules-gpu']
    assert text(set_entry['variant-env']) == 'GPU_VARIANT'
    sources = [text(src) for src in sequence(set_entry['sources'])]
    assert sources[1] == 'kernel-src/modules/gpu'
    assert sources[2] == 'nvidia'
    assert text(set_entry['deb-glob']) == 'gpu-{variant}_*'
    variants = _variants('linux-modules-gpu')
    for sett in ('ia', 'gaming'):
        for flavour in flavours:
            variant = variants[f'{sett}-{flavour}']
            assert _deps(variant) == [f'linux-image-ia-{flavour}'
                                      ], (sett, flavour)
            env = mapping(variant['env'])
            assert text(env['GPU_SET']) == sett
            assert text(env['GPU_FLAV']) == flavour
    for flavour in flavours:
        assert _deps(variants[f'ia-nvidia-{flavour}']) == [
            f'linux-image-ia-{flavour}',
            f'gpu-ia-{flavour}',
        ]
    for name in ('gpu-ia', 'gpu-gaming', 'gpu-ia-nvidia', 'gpu-gaming-nvidia'):
        assert name not in arm64


def _expand_arm64() -> list[dict[str, YamlValue]]:
    """Expand the manifest for arm64 (the sibling helper is amd64-bound).

    Returns:
        The resolved package entry dicts.
    """
    return _expand('arm64')


def _gpu_set_text(sub: str) -> str:
    """The concatenated .cfg text of one GPU module-set directory.

    Args:
        sub: the set subdirectory ('ia' or 'gaming').

    Returns:
        The newline-joined text of every .cfg file, sorted by name.
    """
    mod = (
        REPO / 'workflows' / 'bootc-debs-builder' / 'kernel-src' / 'modules' /
        'gpu'
    )
    return '\n'.join(
        p.read_text(encoding='utf-8') for p in sorted((mod / sub).glob('*.cfg'))
    )


def test_gpu_module_set_overlays_pin_their_profile() -> None:
    """Each set overlay pins its Display Core build; HSA stays compute on.

    gpu-ia: CONFIG_DRM_AMD_DC explicitly unset (the transverse kernel
    fragment default is overridden last-wins by the overlay), HSA/KFD on.
    gpu-gaming: DC on with fbcon. HDCP/DSC/FP are DEAD pins on the 7.2.15
    tree — amdgpu/Kconfig selects the DRM_DISPLAY_* helpers directly, and
    the FULL-SET rewrite dropped them (asserting them would re-introduce
    dead symbols the kconfig gate would reject).
    """
    ia = _gpu_set_text('ia')
    gaming = _gpu_set_text('gaming')
    assert '# CONFIG_DRM_AMD_DC is not set' in ia
    assert 'CONFIG_HSA_AMD=y' in ia
    assert 'CONFIG_HSA_AMD_SVM=y' in ia
    for option in (
        'CONFIG_DRM_AMD_DC=y',
        'CONFIG_DRM_AMD_DC_SI=y',
        'CONFIG_FRAMEBUFFER_CONSOLE=y',
    ):
        assert option in gaming, option
    for dead in (
        'CONFIG_DRM_AMD_DC_FP=y',
        'CONFIG_DRM_AMD_DC_HDCP=y',
        'CONFIG_DRM_AMD_DC_DSC=y',
    ):
        assert dead not in gaming, dead
    assert 'CONFIG_DRM_AMD_DC=y' not in ia


def test_gpu_module_sets_ship_their_loader_policy() -> None:
    """Every set carries its /etc/modprobe.d policy file.

    The in-tree sets blacklist nothing of each other (exactly one is installed);
    the compute profiles keep nouveau away from the open NVIDIA modules, gaming
    pins dc=1 and the gaming-NVIDIA policy enables the nvidia_drm modeset.
    """
    conf_dir = (
        REPO / 'workflows' / 'bootc-debs-builder' / 'kernel-src' / 'modprobe'
    )
    assert (conf_dir / 'dc-gpu-ia.conf'
            ).read_text().rstrip().endswith('blacklist nouveau')
    assert 'options amdgpu dc=1' in (conf_dir /
                                     'dc-gpu-gaming.conf').read_text()
    assert 'blacklist nouveau' in (conf_dir /
                                   'dc-gpu-ia-nvidia.conf').read_text()
    gaming_nv = (conf_dir / 'dc-gpu-gaming-nvidia.conf').read_text()
    assert 'blacklist nouveau' in gaming_nv
    assert 'options nvidia-drm modeset=1' in gaming_nv
    build = text(_packages()['linux-modules-gpu']['build'])
    assert 'cp "${CONF_DIR}/dc-gpu-${GPU_SET}.conf"' in build.replace(
        "'\"", '"'
    )
    assert 'etc/modprobe.d' in build


def test_gpu_module_sets_own_the_kernel_paths_once() -> None:
    """The in-tree sets replace the kernel deb's =m gpu modules, exactly one.

    The control template carries the Replaces/Conflicts placeholders and the
    build computes both: Replaces pins the exact kernel deb, the two in-tree
    sets conflict with each other so exactly one profile build exists; the
    loader-policy variants ship no conflict (their sibling carries it).
    """
    control = (
        REPO / 'workflows' / 'bootc-debs-builder' / 'preinstall' / 'output' /
        'linux-modules-gpu' / 'DEBIAN' / 'control'
    ).read_text(encoding='utf-8')
    for field in (
        'Depends: {{ DEPS }}', 'Replaces: {{ REPLACES }}',
        'Conflicts: {{ CONFLICTS }}'
    ):
        assert field in control, field
    build = text(_packages()['linux-modules-gpu']['build'])
    assert 'REPLACES="linux-image${SEED_SUFFIX} (= ${BUILT_VER})"' in build
    assert 'gpu-${OTHER}-${GPU_FLAVS}' in build
    # The profile build is proved in the build: DC pin greps the final config.
    assert 'CONFIG_DRM_AMD_DC is not set$' in build
    assert 'CONFIG_DRM_AMD_DC=y$' in build


def _podman_build() -> str:
    """Return the podman build script without its comment lines.

    Returns:
        The non-comment lines of the podman entry ``build`` script.
    """
    build = text(_packages()['podman']['build'])
    lines = build.splitlines()
    return '\n'.join(ln for ln in lines if not ln.lstrip().startswith('#'))


def test_podman_is_built_with_seccomp() -> None:
    """Without the seccomp tag every ``podman run`` default profile fails.

    A podman built with only ``exclude_graphdriver_btrfs`` reports
    ``seccompEnabled: false`` and refuses to start the installer's bootc
    container: ``loading seccomp profile ... seccomp not enabled in this
    build``.  The build needs the tag, libseccomp headers, the runtime
    dependency and a link-map check that fails the build if it is lost.
    """
    build = _podman_build()
    tags = re.search(r'-tags "([^"]*)"', build)
    assert tags is not None
    assert 'seccomp' in tags.group(1).split()
    assert 'libseccomp-dev' in build
    assert 'libseccomp.so.2' in build
    control = (
        MANIFEST.parent / 'preinstall' / 'output' / 'podman' / 'DEBIAN' /
        'control'
    ).read_text()
    assert 'libseccomp2' in control


def test_podman_ships_quadlet_and_systemd_generators() -> None:
    """The podman deb carries quadlet and both generator links.

    compose2bootc guests write ``.container`` files; systemd only turns them
    into services through the quadlet generator, which it finds under the
    ``podman-{system,user}-generator`` names.  A build that compiles only
    ``./cmd/podman`` ships neither the binary nor the links, so no unit is ever
    generated.  The upstream Makefile owns the layout: the build uses its
    ``quadlet``/``rootlessport`` targets and its ``install.bin`` recipe with
    ``PREFIX=/usr``, never a hand-copied path.
    """
    build = _podman_build()
    assert 'make -C /build/podman PREFIX=/usr' in build
    assert 'quadlet rootlessport' in build
    assert 'DESTDIR=/output/podman install.bin' in build


def test_podman_quadlet_install_is_proved_from_makefile_paths() -> None:
    """The build derives and checks the quadlet destinations from the Makefile.

    Hard-coding ``/usr/libexec/podman`` in the build would drift from the
    upstream install.  The destinations are read back from the Makefile
    (``LIBEXECPODMAN``, ``SYSTEMDGENERATORSDIR``, ``USERSYSTEMDGENERATORSDIR``),
    and the build fails when the binary, a generator link or a runnable
    generator is missing.
    """
    build = _podman_build()
    for variable in (
        '$(LIBEXECPODMAN)',
        '$(SYSTEMDGENERATORSDIR)',
        '$(USERSYSTEMDGENERATORSDIR)',
    ):
        assert variable in build
    assert 'test "${#_qpaths[@]}" -eq 3' in build
    assert 'test -x "${_quadlet}"' in build
    assert 'test -L "${_gen}"' in build
    assert '"${_sysgen}" -version' in build


def test_podman_ships_api_socket_units() -> None:
    """The podman deb carries podman.socket and podman.service.

    compose2bootc enables ``podman.socket`` in every stack image that mounts a
    docker.sock; without the unit the image build fails.  The units come from
    the upstream ``install.systemd`` target and the build fails when one of the
    four (system and user) is missing.
    """
    build = _podman_build()
    assert 'BUILDTAGS=systemd install.systemd' in build
    for unit in (
        '/output/podman/usr/lib/systemd/system/podman.socket',
        '/output/podman/usr/lib/systemd/system/podman.service',
        '/output/podman/usr/lib/systemd/user/podman.socket',
        '/output/podman/usr/lib/systemd/user/podman.service',
    ):
        assert unit in build


def test_bootupd_depends_on_efibootmgr() -> None:
    """Bootupd execs ``efibootmgr``; the deb must pull it on every arch.

    The amd64 image installed no ``efibootmgr`` (only the arm64 branch of the
    Containerfile did), so ``bootc install`` aborted at the bootloader step with
    ``Clearing EFI boot entries ... No such file or directory``.  The dependency
    belongs to the package that runs the binary.
    """
    build = text(_packages()['bootupd']['build'])
    lines = build.splitlines()
    kept = [ln for ln in lines if not ln.lstrip().startswith('#')]
    deps = [ln for ln in kept if ln.lstrip().startswith('DEPS=')]
    assert len(deps) == 1
    assert 'efibootmgr' in deps[0]


def _engine_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point MANIFEST at a copy whose sibling engine root is under tmp_path.

    Args:
        tmp_path: Scratch directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The DaemonCores-CI root the copied manifest resolves to.
    """
    base = tmp_path / 'tree'
    manifest = (
        base / 'repo' / 'workflows' / 'bootc-debs-builder' / 'packages.yml'
    )
    manifest.parent.mkdir(parents=True)
    source = MANIFEST.read_text(encoding='utf-8')
    _ = manifest.write_text(source, encoding='utf-8')
    monkeypatch.setattr(sys.modules[__name__], 'MANIFEST', manifest)
    return base / 'DaemonCores-CI'


def test_arm64_page_fragments_are_checked_in_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine page fragments are checked when the sibling is present.

    Args:
        tmp_path: Scratch directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    engine = _engine_root(tmp_path, monkeypatch)
    pages = engine / 'build-deb' / 'kernel-shared' / 'pages'
    pages.mkdir(parents=True)
    _ = (pages / '4k').write_text('CONFIG_ARM64_4K_PAGES=y\n', encoding='utf-8')
    _ = (pages / '16k').write_text(
        'CONFIG_ARM64_16K_PAGES=y\nCONFIG_LOCALVERSION="-16k"\n',
        encoding='utf-8',
    )
    test_arm64_has_a_4k_and_a_16k_kernel()


def test_arm_device_fragments_are_checked_in_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each device overlay is checked when the sibling engine is present.

    Args:
        tmp_path: Scratch directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    engine = _engine_root(tmp_path, monkeypatch)
    overlays = engine / 'build-deb' / 'kernel-shared' / 'modules'
    overlays.mkdir(parents=True)
    for device in _variants('linux-modules-arm-device'):
        _ = (overlays / device).write_text(
            'CONFIG_ARCH_BCM2835=y\nCONFIG_SOC=y\n', encoding='utf-8'
        )
    test_every_arm_family_has_a_variant_and_a_fragment()
