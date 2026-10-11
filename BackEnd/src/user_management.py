import uuid
import time
import traceback
import bcrypt
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from user_models import HoldInfo, RegisterUserRequest, RegisterUserResponse, LoginUserRequest, LoginUserResponse
from holds import get_holds, place_hold
from plugins.events import HoldRef, RegistrationRequested, UserRegistered
from plugins.outbox import enqueue as enqueue_event
from plugins.redemption import mint as mint_redeem_link
from plugins.hooks import run_decision_hook
from plugins.resend import issue_hold_session, owner_can_send, resendable_holds
from plugins import registry as plugin_registry
import password_policy
import shared_db

def _hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt (cost factor 12)."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")

def _verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a bcrypt hash."""
    return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))

def generate_uuid_v7() -> str:
    """Generate a UUID v7 (time-ordered UUID)"""
    # UUID v7 format: timestamp (48 bits) + version (4 bits) + random (12 bits) + variant (2 bits) + random (62 bits)
    timestamp_ms = int(time.time() * 1000)  # Current timestamp in milliseconds
    
    # Create UUID v7 manually since Python's uuid module doesn't support v7 yet
    # We'll use uuid4 and modify it to be time-ordered
    base_uuid = uuid.uuid4()
    
    # Replace the first 48 bits with timestamp
    time_high = (timestamp_ms >> 16) & 0xFFFFFFFF
    time_mid = (timestamp_ms >> 4) & 0x0FFF
    time_low = (timestamp_ms & 0x0F) << 12 | (base_uuid.time_low & 0x0FFF)
    
    # Set version to 7
    time_low = (time_low & 0x0FFF) | 0x7000
    
    # Create new UUID with time-ordered components
    uuid_int = (time_high << 96) | (time_mid << 80) | (time_low << 64) | (base_uuid.clock_seq_hi_variant << 56) | (base_uuid.clock_seq_low << 48) | base_uuid.node
    return str(uuid.UUID(int=uuid_int))

def init_users_table():
    """Initialize the users table if it doesn't exist (with UUID v7).

    The schema itself lives in shared_db.init_shared_schema(), next to the other
    shared tables. This name stays because scripts/create_user_database.py calls it.
    """
    shared_db.init_shared_schema()

REGISTRATION_NOT_COMPLETED = "Registration was not completed"
REGISTRATION_UNAVAILABLE = "Registration is temporarily unavailable. Please try again later."
USERNAME_TAKEN = "Username is already taken. Please choose a different username."
INVALID_CREDENTIALS = "Invalid username or password"
ACCOUNT_NOT_READY = "Your account isn't ready yet"

MAX_EMAIL_LENGTH = 254


def _new_error_ref() -> str:
    """A short id that ties a user-visible failure to its server log line."""
    return uuid.uuid4().hex[:8]


def _log_failure(what: str, ref: str) -> None:
    # The traceback goes to the container log only. The response carries just `ref`:
    # exception text can name files, SQL and paths, and used to be shown to the user
    # verbatim (security-management.md §11).
    print(f"[ERROR] {what} failed (ref {ref})")
    traceback.print_exc()


def _email_problem(email: str) -> Optional[str]:
    """Basic syntax only: one @, something either side, no whitespace, <= 254 chars.

    Deliberately not RFC 5322 and not a deliverability check. The aim is that plugins
    (and any future mailer) receive something shaped like an address. Proving the
    address works is what email verification is for.
    """
    if not email:
        return "Please enter an email address."
    if (
        len(email) > MAX_EMAIL_LENGTH
        or email.count("@") != 1
        or any(ch.isspace() for ch in email)
    ):
        return "Please enter a valid email address."
    local, domain = email.split("@")
    if not local or not domain:
        return "Please enter a valid email address."
    return None


def _built_in_problems(username: str, email: str, password: str) -> list[str]:
    """Checks every deployment applies, before any plugin is consulted."""
    problems = []
    if not username.strip():
        problems.append("Please enter a username.")
    email_problem = _email_problem(email)
    if email_problem:
        problems.append(email_problem)
    # Length rules, including the 72-byte limit bcrypt imposes (password_policy.py).
    problems.extend(password_policy.problems(password))
    return problems


def _username_taken(username: str) -> bool:
    with shared_db.connection() as conn:
        return conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is not None


def register_user(request: RegisterUserRequest) -> RegisterUserResponse:
    """Register a new user in the database"""
    try:
        init_users_table()
        if plugin_registry.registration_blocked():
            # plugins.yaml has problems (already logged at startup). Registering
            # anyway would skip a plugin the operator expected to enforce policy.
            return RegisterUserResponse(success=False, message=REGISTRATION_UNAVAILABLE)
        email = request.email.strip()

        problems = _built_in_problems(request.username, email, request.password)
        if problems:
            return RegisterUserResponse(
                success=False, message=REGISTRATION_NOT_COMPLETED, reasons=problems
            )

        # Checked before the hook, so plugins are not called (and the password is not
        # sent anywhere) for a sign-up that would fail anyway. Re-checked inside the
        # insert transaction below, because the hook takes time.
        if _username_taken(request.username):
            return RegisterUserResponse(
                success=False, message=REGISTRATION_NOT_COMPLETED, reasons=[USERNAME_TAKEN]
            )

        # Plugins (password strength, verification, waitlist...) decide before anything
        # is written. With plugins disabled this returns "allow" with no I/O.
        decision = run_decision_hook(
            "user.registration.requested",
            RegistrationRequested(username=request.username, email=email, password=request.password),
        )
        if not decision.allowed:
            reasons = list(decision.messages)
            if decision.unavailable:
                reasons.append(REGISTRATION_UNAVAILABLE)
            return RegisterUserResponse(
                success=False, message=REGISTRATION_NOT_COMPLETED, reasons=reasons
            )

        # Generate UUID v7 for new user
        user_id = generate_uuid_v7()
        # Stamped here, not taken from the client: it is the account's audit record
        # and, for held accounts, their place in a queue.
        created_at = datetime.now(timezone.utc).isoformat()
        # Hashed before the transaction: bcrypt takes a few hundred ms, and the
        # shared database's write lock should not be held for it.
        password_hash = _hash_password(request.password)

        # The user row and its holds commit together or not at all, so a held
        # account can never end up unheld because the second insert failed.
        with shared_db.connection() as conn:
            if conn.execute(
                "SELECT id FROM users WHERE username = ?", (request.username,)
            ).fetchone():
                return RegisterUserResponse(
                    success=False, message=REGISTRATION_NOT_COMPLETED, reasons=[USERNAME_TAKEN]
                )

            conn.execute("""
                INSERT INTO users (id, username, email, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (user_id, request.username, email, password_hash, created_at))
            redeem_links = {}
            for hold in decision.holds:
                place_hold(user_id, hold.name, hold.owner, hold.message, conn=conn)
                if hold.redeemable:
                    redeem_links[hold.name] = mint_redeem_link(
                        user_id, hold.name, hold.redeem_ttl_hours, conn)
            # Same transaction: plugins hear about exactly the accounts that exist.
            # Delivered after commit by the outbox loop; a no-op with plugins off.
            enqueue_event("user.registered", UserRegistered(
                user_id=user_id, username=request.username, email=email,
                holds=[HoldRef(name=h.name, owner=h.owner) for h in decision.holds],
                redeem_links=redeem_links,
            ), conn)

        # Initialize user-specific database
        from db_manager import init_user_database
        init_user_database(user_id)

        # Swap the freshly seeded default LLM over to a per-user Bifrost virtual key.
        # Not for a held account: it may never be admitted, and a virtual key with a
        # budget is a cost. ensure_user_defaults_seeded() self-heals provisioning on
        # the first authenticated request, which can only happen once the holds are
        # gone. provision_default_llm() swallows its own failures, but an import error
        # would still escape and cost the caller an account they've already been
        # charged for.
        if not decision.holds:
            try:
                from bifrost_manager import provision_default_llm
                provision_default_llm(user_id, request.username)
            except Exception as e:
                print(f"[Bifrost] Provisioning skipped for user {user_id}: {e}")

        return RegisterUserResponse(
            success=True,
            message="User registered successfully",
            user_id=user_id,
            holds=[HoldInfo(name=h.name, message=h.message) for h in decision.holds],
        )

    except Exception:
        ref = _new_error_ref()
        _log_failure("Registration", ref)
        return RegisterUserResponse(
            success=False,
            message="Registration failed",
            error=ref
        )

def login_user(request: LoginUserRequest) -> LoginUserResponse:
    """Authenticate user login.

    Outcomes, in the order they are decided:
    - unknown user, inactive user, or wrong password: one identical response, so
      a caller cannot tell which (security-management.md §3);
    - correct password on a held account: not authenticated, plus the holds, so the
      owner learns what to do next. Only reachable with the right password, so it
      tells a username-guesser nothing;
    - otherwise authenticated.
    """
    try:
        init_users_table()
        with shared_db.connection() as conn:
            # Find user by username; verification happens in Python since bcrypt
            # hashes are salted and can't be matched with SQL '='.
            user = conn.execute("""
                SELECT id, password_hash
                FROM users
                WHERE username = ? AND is_active = 1
            """, (request.username,)).fetchone()

            if user is None:
                return LoginUserResponse(
                    success=True,
                    authenticated=False,
                    message=INVALID_CREDENTIALS
                )

            user_id, stored_hash = user

            try:
                password_ok = _verify_password(request.password, stored_hash)
            except ValueError:
                # Not a valid bcrypt hash (e.g. a row predating bcrypt) — there's no
                # way to verify against it, so treat it as a failed login.
                password_ok = False

            if not password_ok:
                return LoginUserResponse(
                    success=True,
                    authenticated=False,
                    message=INVALID_CREDENTIALS
                )

            # Checked whether or not plugins are enabled: if an operator switches
            # plugins off while accounts are still held, those accounts stay out
            # rather than being let in by a config change nobody meant as approval.
            held = get_holds(user_id, conn=conn)
            if held:
                # Holds whose link the owner may ask for again (CORE-14). Only offered
                # when the owning plugin can actually send it.
                resendable = {
                    name for name in resendable_holds(user_id, conn)
                    if owner_can_send(name)
                }
                return LoginUserResponse(
                    success=True,
                    authenticated=False,
                    message=ACCOUNT_NOT_READY,
                    holds=[
                        HoldInfo(name=h["name"], message=h["message"],
                                 resendable=h["name"] in resendable)
                        for h in held
                    ],
                    hold_session=issue_hold_session(user_id, conn) if resendable else None,
                )

            # Update last login time
            conn.execute("""
                UPDATE users
                SET last_login = ?
                WHERE id = ?
            """, (datetime.now().isoformat(), user_id))

        return LoginUserResponse(
            success=True,
            authenticated=True,
            message="Login successful",
            user_id=user_id
        )

    except Exception:
        ref = _new_error_ref()
        _log_failure("Login", ref)
        return LoginUserResponse(
            success=False,
            authenticated=False,
            message="Login failed",
            error=ref
        )

def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    """Get user information by ID"""
    try:
        init_users_table()
        conn = shared_db.connect()
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT id, username, email, created_at, last_login, is_active
            FROM users 
            WHERE id = ? AND is_active = 1
        """, (user_id,))
        
        user = cursor.fetchone()
        conn.close()
        
        if user:
            return {
                "id": user[0],
                "username": user[1],
                "email": user[2],
                "created_at": user[3],
                "last_login": user[4],
                "is_active": user[5]
            }
        else:
            return None
            
    except Exception as e:
        print(f"Error getting user by ID: {e}")
        return None