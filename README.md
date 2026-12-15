# Cell Vault

Cell line inventory for research labs: freezer positions, batches, usage, cultures, documents and team workspaces.
Deployment is described in [DEPLOYMENT.md](DEPLOYMENT.md).

## Running the tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a throwaway SQLite database. They never touch `DATABASE_URL` from your `.env`.

---

## Super admin

A super admin runs the whole platform. They can see every lab and user, manage billing state, and act on accounts.
A super admin is **not part of any lab**: they own no workspace, belong to none, and have no plan.

### Creating one

Super admins can only be created from the command line, on a machine that has access to the production database.
Registration and web forms can't create one.

```bash
flask --app app create-superadmin you@yourcompany.com
# Password: (asked twice, at least 12 characters, not shown)
```

- Use a **separate email address**. The command refuses an address that already has an account, because a super admin must not also be a lab user.
- On Render, run it from the service's **Shell** tab. Locally, run it with `DATABASE_URL` pointing at the right database.
- There is no command to demote a super admin. To remove one, change their `role` in the database by hand. This is deliberate: nobody can do it from the web.

### Signing in

Sign in at the normal `/login` page. A super admin is always taken to **`/superadmin`** and can't open lab pages.
For anyone else, every `/superadmin` URL returns *404 Not Found*. Signed-out visitors also get the 404, so the console's existence isn't revealed.

**Turn on two-factor authentication straight away.** Go to `/superadmin/security`, scan the QR code with an authenticator app (Google Authenticator, 1Password, Authy…) and enter a code to confirm. From then on, every sign-in asks for a 6-digit code after the password.

### What the console does

| Page | What you can do |
|---|---|
| **Overview** | Graphs for the last 7 days, 30 days, 13 weeks or 12 months: revenue, sign-ups, total accounts, accounts adding records, records added, what new accounts do, and checkouts. Below them, today's totals, accounts by plan, last sign-ins, plans ending soon, the newest accounts and recent console activity. |
| **Organizations** | Search by name or owner email, filter by state, and see plan, subscription status and user count. The detail page shows the members and inventory counts. **Suspend / reactivate**, **delete / restore**. |
| **Users** | Search by email, name or username, and filter by organization, role or banned status. The detail page has **ban / unban**, **force password reset**, **log in as**, and subscription actions. |
| **Subscription actions** | **Change plan** (runs N days from today), **extend** the plan or trial by N days, **cancel**. |
| **User page: features and limits** | Switch any feature **on or off for that person**, optionally until a date, and set their own cell line limit. Also: send them a message, mark their email as verified, give them an offer. |
| **Payments** | Every payment, with search and status filter, and revenue totals for the last 30 days and all time. |
| **Pricing** | Monthly and yearly prices in INR and USD, the free trial (on/off and length), and the Bench plan's cell line limit. |
| **Offers** | Percentage discounts for chosen accounts or everyone: one payment or every payment, with an optional last day and a maximum number of accounts. |
| **Features** | Switch a feature off for everyone. |
| **Settings** | Open or close sign-ups, maintenance mode, and the announcement bar. |
| **Audit log** | Every console action: who did it, what, to whom, when, and from which IP. Filter by actor, action and date. |

Every action is a POST form with a CSRF token, and asks for confirmation before it runs.

### What each action does

- **Ban.** The user is signed out on their next click, and sign-in shows "This account has been suspended", with your reason. Their data is kept.
- **Suspend organization.** The owner is signed out and can't sign in. They see the reason you gave. Members keep their own accounts, but lose access to that workspace and its data.
- **Delete organization.** This is a *soft delete*: the organization is hidden from lists and blocked like a suspension, but no data is removed, and **Restore** brings it back.
- **Cancel subscription.**
  1. Auto-renewal is first cancelled **at Razorpay**. If Razorpay can't be reached, nothing changes and you see an error.
  2. The account then drops to the free Bench plan straight away. Members who borrowed the owner's plan lose the Lab features too.
  3. The user sees a "subscription cancelled" notice, and buying a plan again lifts it.
  4. No refund is issued; do refunds in the Razorpay dashboard.
- **Change plan.** Sets the plan from today. Any auto-renewal for a *different* plan is cancelled at Razorpay, because its next charge would switch the plan back.
- **Extend.** Adds days to the plan's end date. If the account is on its free trial, the trial is extended too.
- **Force password reset.**
  - The password is replaced with an unknown random one, which signs the user out on every device.
  - At sign-in they are told to use **Forgot password**. Choosing a new password clears the flag.
- **Log in as.** Opens the app as that user, with an orange banner and a **Return to super admin** button.
  - Start and end are both written to the audit log.
  - While you are signed in as someone, you can't change their password, pay, start a trial or change billing.
  - You can't log in as another super admin, or as a banned or suspended user.

### How features, prices and offers work

- **Which switch wins.** Off for everyone beats everything. Next comes the switch on the user, then the plan. Switching a feature on or off for a lab owner also changes it for that owner's workspace.
- **Price changes** apply to new checkouts. Running auto-renewals keep charging the amount the customer agreed to.
- **Offers** are applied automatically; there is no code to type. If several fit, the biggest discount is used.
  - A *one payment* offer is charged once, without auto-renewal, because Razorpay would repeat the discounted amount.
  - An *every payment* offer can renew automatically. Ending the offer does not change renewals already started with it.
  - The most you can discount is 90%. To give a plan for free, use **Change plan**.
- **Maintenance mode** shows everyone except super admins a "Back soon" page. `/login`, `/health` and Razorpay payments already under way keep working.

### Rules that always hold

- A super admin can't ban, reset or log in as **themselves or any other super admin**. Their console pages show no actions.
- Every console action writes an `audit_log` row in the same database commit as the change. An action that fails writes nothing.
- Login is rate-limited: 30 attempts per IP and 10 per email per 15 minutes. The 2FA step allows 5 codes per 5 minutes, then you start over.
- A subscription's status is `active`, `past_due` or `cancelled`. `past_due` is set when Razorpay gives up retrying a renewal (the `subscription.halted` webhook), and paying again clears it.

### Database changes

These columns and the `audit_log` table are added automatically on startup (`_add_missing_columns()` in `app.py`). Every new column has a default, so existing rows keep working.
The same changes are recorded in [migrations/2026_12_superadmin.sql](migrations/2026_12_superadmin.sql), in case you ever need to apply them by hand.

| Table | Added |
|---|---|
| `user` | `is_banned`, `banned_reason`, `last_login_at`, `must_reset_password`, `totp_secret` |
| `workspace` | `is_active`, `suspended_reason`, `deleted_at` |
| `subscription` | `status`, `cancelled_at` |
| `user` | `cell_line_limit` |
| `payment`, `auto_renewal` | `offer_id` |
| `platform_setting`, `feature_override`, `offer`, `offer_recipient` | new tables, see [migrations/2026_12_platform_controls.sql](migrations/2026_12_platform_controls.sql) |
| `audit_log` | new table: `actor_id`, `action`, `target_type`, `target_id`, `details` (JSON), `ip_address`, `created_at` |

### Where the code is

- `core/superadmin.py`: the `super_admin_required` decorator, every action, and the audit log.
- `core/platform_admin.py`: pricing, features, offers, settings and messages. `core/platform_settings.py` stores the settings, `core/offers.py` picks the discount at checkout.
- `core/platform_stats.py`: the numbers on the Overview. `static/js/console_charts.js` draws the graphs.
- `core/enforcement.py`: the check that runs before every request (bans, suspensions, keeping super admins in the console).
- `core/totp.py`: two-factor codes (RFC 6238, standard library only).
- `routes/superadmin_routes.py` and `routes/superadmin_templates/superadmin/`: the console and its templates.
- `tests/test_superadmin.py`, `tests/test_platform_controls.py` and `tests/test_platform_stats.py`: the tests.
