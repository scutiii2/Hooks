"""The user's yes before anything goes to Claude. Fails closed: no terminal or no answer means no."""
import sys

from .store import OptError


class CallDenied(OptError):
    """The call was not approved, or may not be asked for (call cap, no terminal)."""


class Approver:
    """Asks per call; "a" approves the rest of this command (one Approver lives for one command)."""

    def __init__(self, ask=input, out=print, interactive: bool | None = None):
        self.ask, self.out = ask, out
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.approve_rest = False

    def approve(self, summary: str, prompt: str) -> str:
        """"approved", "auto-approved" or "denied"."""
        self.out(f"\n{summary}")
        if not self.interactive:
            self.out("No interactive terminal, so nobody can approve. Run the command in your own terminal.")
            return "denied"
        if self.approve_rest:
            return "auto-approved"
        while True:
            try:
                answer = self.ask("Send to Claude? [y] send  [v] view  [n] stop  [a] approve rest: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return "denied"
            if answer == "v":
                self.out(prompt)
            elif answer in ("y", "a"):
                self.approve_rest = answer == "a"
                return "approved"
            elif answer == "n":
                return "denied"
