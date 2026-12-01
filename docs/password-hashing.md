# How we store passwords

This is a plain-English explanation of what happens to your password when you
register or log in to App Aftercare, written so you don't need a security background to
follow it. Every claim links to the code that backs it, so a developer can check the
explanation against reality.

Almost everything described here lives in one file:
[`BackEnd/src/user_management.py`](../BackEnd/src/user_management.py).

## 1. The short version

**We never store your password.** Not encrypted, not hidden, not obfuscated — we
simply don't keep it.

What we keep instead is a *fingerprint* of it. When you pick a password, we run it
through a one-way scrambler and store only the scrambled result. The scrambling is
one-way in the same sense that a paper shredder is: turning the page into confetti is
easy, turning the confetti back into the page is not. A safe would be the wrong
analogy — a safe implies there's a key somewhere that opens it. There is no key here.
Nobody at App Aftercare can look up your password, and neither can anyone who steals the
database.

That raises an obvious question — if we don't know your password, how do we check it
when you log in? Section 4 answers that.

## 2. What actually gets stored

User accounts live in a single SQLite table, created with the other shared tables by
`init_shared_schema()` at [shared_db.py:71-80](../BackEnd/src/shared_db.py#L71-L80)
(`init_users_table()` in user_management.py delegates to it):

```sql
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login TEXT,
    is_active BOOLEAN DEFAULT 1
)
```

Note the column name: `password_hash`, not `password`. There is no `password` column
anywhere in this project, and no `salt` column either — you'll see why in a moment.

A stored value looks like this — 60 characters, and this is the *entire* record of a
user's password:

```
$2b$12$Nt7kQxV1cJ8pL0hZbW3sSuk9rTgYf2mQeD4vXhA6oPjR8sKwLcE1a
```

It breaks into three parts, separated by `$`:

| Part | Meaning |
|---|---|
| `2b` | which scrambling algorithm was used — bcrypt |
| `12` | the **cost factor**: how much work the scrambling took (section 3) |
| `Nt7kQx…` | the **salt** (first 22 characters) followed by the scrambled fingerprint |

The salt is stored right there in the same string, which is why the table needs no
separate column for it. The salt isn't a secret — it just has to be *different for
every password*, and section 3 explains why that matters so much.

## 3. What happens when you register

One small function does the work, at
[user_management.py:16-18](../BackEnd/src/user_management.py#L16-L18):

```python
def _hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt (cost factor 12)."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
```

Three lines, but two important ideas are packed into them.

**The salt (`bcrypt.gensalt`).** Before scrambling, we generate a chunk of random
data and mix it into your password. A fresh, different one for every password we ever
hash.

Why bother? Without a salt, the same password always scrambles to the same result.
That's a gift to an attacker: they can pre-compute the fingerprints of the ten million
most common passwords once (a "rainbow table"), then match that list against a stolen
database and instantly crack every account using a common password. Worse, identical
fingerprints in the table would reveal which users share a password.

With a per-password salt, none of that works. Two people who both chose
`hunter2` end up with completely different stored values, a pre-computed table is
useless because the attacker didn't know your salt in advance, and cracking a thousand
accounts means doing the work a thousand separate times instead of once.

**The cost factor (`rounds=12`).** bcrypt is *deliberately slow*. The `12` means the
scrambling repeats about 2¹² — roughly four thousand — times before producing a result.

This sounds like a bug and is actually the whole point. For you, logging in once, it
costs a few hundred milliseconds you won't notice. For an attacker holding a stolen
database and trying to guess billions of candidate passwords, that same delay
multiplies into years or centuries of computer time. Slowness is the defence. A fast
algorithm would let them try billions of guesses per second; bcrypt at cost 12 drops
that to a few thousand.

The hashing happens once in `register_user()`
([user_management.py](../BackEnd/src/user_management.py)), just before the insert. It's
done *before* the database transaction opens, so the shared database isn't locked for
the few hundred milliseconds bcrypt takes:

```python
password_hash = _hash_password(request.password)

with shared_db.connection() as conn:
    ...
    conn.execute("""
        INSERT INTO users (id, username, email, password_hash, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (user_id, request.username, email, password_hash, created_at))
```

The plaintext password exists only as a local variable for the duration of that one
request. It is never written to disk and never logged.

**The order of a registration.**

1. Built-in checks: every field present, the email shaped like an address, the
   username free, and the password's length
   ([password_policy.py](../BackEnd/src/password_policy.py)). Any problem comes back as a
   list of reasons, all at once.

   The length rule is configurable: `AFTERCARE_PASSWORD_MIN_LENGTH` (default 6, a
   deliberately low floor; the cloud password-policy plugin enforces more) and
   `AFTERCARE_PASSWORD_MAX_LENGTH` (default 64), counted in characters after Unicode NFKC
   normalisation. The registration form shows the same numbers. On top of that sits a
   fixed limit of **72 bytes**. bcrypt only uses the first 72 bytes of a password, and
   the bcrypt version used here (5.0) raises an error beyond them, so longer passwords
   are refused with a reason before bcrypt ever sees them. Passwords are hashed exactly
   as typed; the normalisation is only for counting.
2. With plugins enabled (cloud only), the configured plugins are asked. One can
   reject the sign-up (a password-strength plugin, say) or place a hold on it.
   **The password goes only to a plugin the operator explicitly opted in**, only on that
   one synchronous call, and is never stored or logged on the way
   ([plugins.md §6](./plugins.md#6-sync-decisions)). Plugins are asked only after step 1
   passes, so the password is never sent for a sign-up that would fail anyway.
3. The user row and any holds are written in one transaction.

A failure is logged server-side with a short reference, and only that reference is
returned, never the exception text. `created_at` is stamped by the server.

## 4. What happens when you log in

Back to the question from section 1: if we don't know your password, how can we check
it?

We don't decrypt anything — we *can't*. Instead we take the password you just typed,
run it through the exact same scrambler using the salt from your stored record, and
compare the two fingerprints. Match means you typed the right password. That's the
whole trick: we never learn your password, we only ever confirm that a fresh scramble
matches the old one.

This has a consequence worth pointing out, because the code carries a comment
explaining it, in `login_user()` ([user_management.py](../BackEnd/src/user_management.py)):

```python
# Find user by username; verification happens in Python since bcrypt
# hashes are salted and can't be matched with SQL '='.
cursor.execute("""
    SELECT id, password_hash
    FROM users
    WHERE username = ? AND is_active = 1
""", (request.username,))
```

A naive login would query `WHERE username = ? AND password_hash = ?`. That's
impossible here: every hash contains its own random salt, so we have to fetch the
stored hash *first* to learn the salt, then do the comparison in Python. The
comparison itself is one call, `_verify_password()` in the same file:

```python
def _verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a bcrypt hash."""
    return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))
```

`bcrypt.checkpw` reads the salt and cost factor out of the stored string, re-runs the
scramble on what you typed, and compares.

One more deliberate detail: whether the username doesn't exist or the password was
wrong, you get the *same* message —
`"Invalid username or password"`. That's not laziness. If the two cases gave different
answers, an attacker could feed in usernames and learn which accounts exist before
starting to guess passwords at all. Disabled accounts (`is_active = 0`) are
indistinguishable from non-existent ones for the same reason.

**Held accounts are the one exception, and only after the right password.** An account
can carry *holds*, such as "email not verified" or "on the waitlist"
([plugins.md §8](./plugins.md#8-holds-and-redeem-links)). If the password is correct
but the account is held, login doesn't succeed. It says "Your account isn't ready yet"
and lists what's outstanding, so the person knows what to do instead of resetting a
password that was fine. A wrong password on a held account still gets the identical
"Invalid username or password", so holds tell someone guessing usernames nothing.

## 5. Where the code lives

Everything in one table, for anyone who wants to read the source directly:

| Concern | Location |
|---|---|
| Hashing a new password | [`_hash_password`](../BackEnd/src/user_management.py#L16-L18) — user_management.py:16-18 |
| Checking a password | [`_verify_password`](../BackEnd/src/user_management.py#L20-L22) — user_management.py:20-22 |
| The `users` table definition | [`init_shared_schema`](../BackEnd/src/shared_db.py#L71-L80) — shared_db.py:71-80 |
| Registration flow | [`register_user`](../BackEnd/src/user_management.py#L114-L221) — user_management.py:114-221 |
| Login flow | [`login_user`](../BackEnd/src/user_management.py#L223-L302) — user_management.py:223-302 |
| Account holds | [`holds.py`](../BackEnd/src/holds.py) |
| The HTTP endpoints | [main.py:462-476](../BackEnd/src/main.py#L462-L476) |

Supporting facts:

- The library is the [`bcrypt`](https://pypi.org/project/bcrypt/) package, pinned as
  `bcrypt>=5.0.0` in [BackEnd/pyproject.toml](../BackEnd/pyproject.toml#L8).
- Cost factor 12 is **hardcoded** — there's no environment variable or config file
  entry that changes it. Raising it means editing line 13.
- There is no "pepper" (a site-wide secret mixed in on top of the salt).
- Accounts live in `BackEnd/db/persistent_data.sqlite`. The per-user content databases
  under `db/users/` hold no credentials at all.
- Both endpoints are rate limited — 5 registrations per hour, 10 login attempts per
  minute ([main.py:463](../BackEnd/src/main.py#L463),
  [main.py:469](../BackEnd/src/main.py#L469)) — which further limits online guessing.
- `get_user_by_id()`
  ([user_management.py:304-333](../BackEnd/src/user_management.py#L304-L333))
  deliberately selects every column *except* `password_hash`, so the hash never leaves
  this module.

## 6. What this protects against — and what it doesn't

**It protects against a database leak.** If someone walks off with
`persistent_data.sqlite`, they get a list of usernames and 60-character strings. They
cannot log in as anyone, and they cannot recover anyone's password to try on their
email or bank. That's the main thing password hashing buys you, and it works.

**It does not make a weak password safe.** bcrypt slows guessing down; it doesn't stop
it. If your password is `password123`, an attacker will find it whether it took them a
second or a week — it's near the top of every guessing list. Hashing protects the
*unpredictable* password, not the obvious one.

Some honest gaps in the current implementation:

> **No strength or length rules.** `RegisterUserRequest.password` is an unconstrained
> string ([user_models.py](../BackEnd/src/user_models.py#L7)) — nothing rejects a
> one-character password. The registration form only checks that the two
> confirm-password boxes match.
>
> **No password change or reset flow.** There is currently no way for a user to change
> their password or recover a forgotten one. Nothing in the codebase ever rewrites
> `password_hash` after registration — the value written when the account is created is
> the value it keeps for life.

**The password does travel in plaintext to the API.** The Streamlit UI POSTs the raw
password to `/api/login-user`
([Web/src/main.py:111-158](../Web/src/main.py#L111-L158)) — that's unavoidable, since the
server has to see the password to hash it. Protecting that hop is TLS's job, which is
a deployment concern (see [deploy-k8s.md](./deploy-k8s.md)) and is not enforced by the
application code. Over plain HTTP, hashing at rest doesn't help you.

**Hashing is not the same as the encryption used elsewhere.** LLM API keys are
*encrypted* with Fernet ([llm-keys.md](./llm-keys.md),
[db_crypto.py](../BackEnd/src/db_crypto.py)) rather than
hashed, because the application genuinely needs to read them back to call the provider.
That's reversible by design. Passwords are hashed precisely because nothing should ever
need to read them back. Two different tools for two different jobs — don't confuse the
guarantees.
