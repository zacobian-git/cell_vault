# Unuseable Files

This directory contains files that have been identified as potentially unused or redundant in the Cell Vault project. These files are stored here temporarily before permanent deletion to ensure no important code is lost.

Files in this directory:

1. `create_sqlite_db.py` - A utility script for creating SQLite database that's likely no longer needed as the database is already set up.
2. `check_admin_permissions.py` - A diagnostic script for checking admin permissions that's not part of the main application flow.
3. `fix_admin_permissions.py` - A utility script for fixing admin permissions that's likely only needed for one-time fixes.
4. `upi_routes.py` - Contains UPI payment routes that appear to be incomplete (using placeholder API keys) and not integrated into the main application.

These files can be safely removed if they're confirmed to be unnecessary for the application's functionality.