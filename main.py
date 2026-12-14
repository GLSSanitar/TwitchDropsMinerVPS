#!/usr/bin/env python3
"""
TwitchDropsMiner - Main entry point

This is a simple launcher that runs the src package as a module.
All application code is in the src/ directory.
"""

if __name__ == "__main__":
    import sys

    arguments = sys.argv[1:]
    if "--factory-reset" in arguments or "--yes" in arguments:
        if (
            arguments.count("--factory-reset") != 1
            or any(argument not in {"--factory-reset", "--yes"} for argument in arguments)
        ):
            print("Use --factory-reset alone, or with --yes to skip the confirmation prompt.", file=sys.stderr)
            raise SystemExit(2)

        if "--yes" not in arguments:
            if not sys.stdin.isatty():
                print("Run --factory-reset --yes in a non-interactive terminal.", file=sys.stderr)
                raise SystemExit(2)
            try:
                confirmation = input(
                    "This erases saved Twitch sessions, account settings, dashboard auth, and Instances. "
                    "Type RESET to continue: "
                )
            except EOFError:
                confirmation = ""
            if confirmation != "RESET":
                print("Factory reset cancelled.")
                raise SystemExit(1)

        from src.config.factory_reset import reset_to_defaults

        try:
            changed = reset_to_defaults()
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Factory reset failed: {error}", file=sys.stderr)
            raise SystemExit(2) from error
        print("Factory reset complete. Application data is back to defaults.")
        if changed:
            print("Cleared or updated:")
            for path in changed:
                print(f"  {path}")
        raise SystemExit(0)

    if "--reset-web-password" in sys.argv[1:]:
        if sys.argv[1:] != ["--reset-web-password"]:
            print("--reset-web-password cannot be combined with other options.", file=sys.stderr)
            raise SystemExit(2)
        from src.web.auth_reset import reset_web_password_setup

        updated = reset_web_password_setup()
        if updated:
            print("Dashboard password setup reset. Updated:")
            for path in updated:
                print(f"  {path}")
            print("Restart TDM; the first-run password setup page will be shown again.")
        else:
            print("No saved dashboard password setup was found.")
        raise SystemExit(0)

    import runpy

    # Run the src package as a module
    runpy.run_module("src", run_name="__main__")
