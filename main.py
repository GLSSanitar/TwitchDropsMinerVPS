#!/usr/bin/env python3
"""
TwitchDropsMiner - Main entry point

This is a simple launcher that runs the src package as a module.
All application code is in the src/ directory.
"""

if __name__ == "__main__":
    import sys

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
