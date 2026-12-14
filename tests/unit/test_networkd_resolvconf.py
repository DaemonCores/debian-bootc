"""Unit tests for the networkd to openresolv bridge.

The script works under ``$INSTALL_ROOT`` so it can run outside an image.
"""

import os
import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / 'src' / 'basepostinstall'
SCRIPT = SRC / 'usr' / 'libexec' / 'debian-bootc' / 'networkd-resolvconf'
STOCK = '# https://1.1.1.1 (privacy)\nnameserver 1.1.1.1\n'


def _run(root: Path, state: str, conf: str) -> str | None:
    """Run the bridge against a scratch root with a recording resolvconf.

    Args:
        root: Directory used as ``INSTALL_ROOT``.
        state: Content of the networkd state file.
        conf: Initial content of ``resolv.conf``.

    Returns:
        What was fed to ``resolvconf``, or None when it was not called.
    """
    (root / 'run/systemd/netif').mkdir(parents=True)
    _ = (root / 'run/systemd/netif/state').write_text(state)
    (root / 'etc').mkdir()
    _ = (root / 'etc/resolv.conf').write_text(conf)
    fed = root / 'fed'
    tool = root / 'bin/resolvconf'
    tool.parent.mkdir()
    _ = tool.write_text(f'#!/bin/sh\ncat > "{fed}"\n')
    tool.chmod(0o755)
    _ = subprocess.run([str(SCRIPT)],
                       check=True,
                       env={
                           **os.environ, 'INSTALL_ROOT': str(root),
                           'PATH': f'{tool.parent}:{os.environ["PATH"]}'
                       },
                       timeout=10)
    return fed.read_text() if fed.exists() else None


def test_lease_resolvers_replace_the_image_file(tmp_path: Path) -> None:
    """The lease resolvers reach resolvconf and the image file is removed.

    Args:
        tmp_path: Scratch directory used as the install root.
    """
    fed = _run(
        tmp_path, 'DNS=192.0.2.1 192.0.2.2\nDOMAINS=example.test\n', STOCK
    )
    assert fed == (
        'nameserver 192.0.2.1\nnameserver 192.0.2.2\n'
        'search example.test\n'
    )
    assert not (tmp_path / 'etc/resolv.conf').exists()


def test_without_resolver_nothing_changes(tmp_path: Path) -> None:
    """A state file without DNS leaves the system as it is.

    Args:
        tmp_path: Scratch directory used as the install root.
    """
    assert _run(tmp_path, 'OPER_STATE=routable\n', STOCK) is None
    assert (tmp_path / 'etc/resolv.conf').read_text() == STOCK


def test_hand_written_file_is_kept(tmp_path: Path) -> None:
    """A hand-written file is neither removed nor handed to openresolv.

    Args:
        tmp_path: Scratch directory used as the install root.
    """
    assert _run(tmp_path, 'DNS=192.0.2.1\n', 'nameserver 192.0.2.9\n') is None
    assert (tmp_path / 'etc/resolv.conf').exists()
