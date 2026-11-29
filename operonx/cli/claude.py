"""``operonx claude``: the Claude Code sign-ins an ``api_type: claude-code`` resource answers with.

    operonx claude status [--account NAME]   who a call would run as: own, shared, the machine's login
    operonx claude login  [--account NAME]   print the sign-in link, then take the code the page shows
    operonx claude logout [--account NAME]   sign that one out

No ``--account``: the shared sign-in, used by every caller with none of their own. A sign-in lives in
``~/.operonx/claude/<account>/`` (``--home`` or ``OPERONX_CLAUDE_HOME`` moves it); the machine's own
Claude Code login is read, never signed in or out. See ``operonx.providers.llms.claude_code``.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from typing import Optional, Sequence

from operonx.providers.llms import claude_code

__all__ = ["main"]


async def _status(args: argparse.Namespace) -> int:
    got = await claude_code.status(args.account, root=args.home)
    who = f"account {args.account!r}" if args.account else "a caller with no account"
    if not got["signed_in"]:
        print(
            f"{who}: not signed in — `operonx claude login`"
            + (" --account …" if args.account else "")
        )
        return 1
    kind = {
        "own": "their own sign-in",
        "shared": "the shared sign-in",
        "machine": "this machine's login",
    }
    print(f"{who}: {kind[got['source']]} ({got['email'] or 'signed in'})")
    return 0


async def _login(args: argparse.Namespace) -> int:
    login = await claude_code.start_login(args.account, root=args.home, method=args.method)
    print(f"Open this link, sign in, and copy the code the page shows:\n\n  {login.url}\n")
    try:
        code = await asyncio.to_thread(getpass.getpass, "Code (not shown): ")
    except (EOFError, KeyboardInterrupt):
        await login.cancel()
        print("\nCancelled.")
        return 1
    got = await login.finish(code)
    if got["signed_in"]:
        print(f"Signed in as {got['email'] or 'a Claude account'}.")
        return 0
    print(f"error: {got['error']}", file=sys.stderr)
    return 1


async def _logout(args: argparse.Namespace) -> int:
    await claude_code.logout(args.account, root=args.home)
    print("Signed out.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="operonx claude", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("status", "who a call would run as"),
        ("login", "sign in by link and code"),
        ("logout", "sign out"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--account", help="whose sign-in (default: the shared one)")
        p.add_argument("--home", help="where sign-ins live (default: ~/.operonx/claude)")
        if name == "login":
            p.add_argument(
                "--method", choices=sorted(claude_code.LOGIN_METHODS), default="claudeai"
            )
    args = parser.parse_args(argv)
    try:
        return asyncio.run(
            {"status": _status, "login": _login, "logout": _logout}[args.command](args)
        )
    except (claude_code.ClaudeCodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
