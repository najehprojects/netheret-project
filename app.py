import os
from pathlib import Path
from functools import wraps
from datetime import datetime, timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, abort
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user,
    logout_user, login_required, current_user
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash


# APPLICATION SETUP

app = Flask(__name__, static_folder="css", static_url_path="/css")

app.config["SQLALCHEMY_DATABASE_URI"] = (
    "sqlite:///" + str(Path(app.instance_path) / "database.db")
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SECRET_KEY"] = os.environ.get(
    "NETHERET_SECRET_KEY",
    "dev-key-change-this-before-deployment"
)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

db = SQLAlchemy(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

csrf = CSRFProtect(app)


# DATABASE MODELS

class Ticket(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer = db.Column(db.String(100), nullable=False)
    issue = db.Column(db.String(255), nullable=False)
    priority = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(30), nullable=False)
    assigned_tier = db.Column(db.Integer, nullable=False, default=1)

    # These fields are optional. A ticket without scheduled_at
    # is an ordinary support ticket.
    location = db.Column(db.String(200), nullable=True)
    equipment = db.Column(db.String(150), nullable=True)
    scheduled_at = db.Column(db.DateTime, nullable=True)
    assigned_engineer_id = db.Column(
        db.Integer, db.ForeignKey("user.id"), nullable=True
    )
    created_by = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    source_job_id = db.Column(db.Integer, nullable=True, unique=True)

    assigned_engineer = db.relationship(
        "User",
        foreign_keys=[assigned_engineer_id]
    )


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    engineer_level = db.Column(db.Integer, nullable=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class TicketLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(
        db.Integer, db.ForeignKey("ticket.id"), nullable=False
    )
    author = db.Column(db.String(120), nullable=False)
    note = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    ticket = db.relationship(
        "Ticket",
        backref=db.backref(
            "logs",
            lazy=True,
            order_by="TicketLog.created_at"
        )
    )


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ROLE PERMISSIONS

def roles_required(*allowed_roles):
    def decorator(function):
        @wraps(function)
        @login_required
        def wrapper(*args, **kwargs):
            if current_user.role not in allowed_roles:
                abort(403)

            return function(*args, **kwargs)

        return wrapper

    return decorator


def can_access_scheduled_ticket(ticket):
    if current_user.role == "manager":
        return True

    return (
        current_user.role == "engineer"
        and ticket.assigned_engineer_id == current_user.id
    )


# DASHBOARD

@app.route("/")
@roles_required("manager", "engineer")
def dashboard():
    tickets = Ticket.query.order_by(Ticket.id.desc()).all()

    return render_template(
        "dashboard.html",
        tickets=tickets
    )


# TICKET QUEUE

@app.route("/tickets")
@roles_required("manager", "engineer")
def ticket_list():
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "")
    priority = request.args.get("priority", "")

    query = Ticket.query

    if search:
        query = query.filter(db.or_(
            Ticket.issue.ilike(f"%{search}%"),
            Ticket.customer.ilike(f"%{search}%"),
            db.cast(Ticket.id, db.String).ilike(f"%{search}%")
        ))

    if status:
        query = query.filter_by(status=status)

    if priority:
        query = query.filter_by(priority=priority)

    tickets = query.order_by(Ticket.id.desc()).all()

    selected_id = request.args.get("ticket", type=int)
    selected_ticket = (
        db.session.get(Ticket, selected_id)
        if selected_id else None
    )

    if selected_ticket is None and tickets:
        selected_ticket = tickets[0]

    return render_template(
        "tickets.html",
        tickets=tickets,
        selected_ticket=selected_ticket,
        search=search,
        selected_status=status,
        selected_priority=priority
    )


@app.route("/tickets/<int:ticket_id>/note", methods=["POST"])
@roles_required("manager", "engineer")
def add_ticket_note(ticket_id):
    ticket = db.get_or_404(Ticket, ticket_id)
    note = request.form.get("note", "").strip()

    # Scheduled tickets use the Jobs update form instead.
    if ticket.scheduled_at is not None:
        flash(
            "Use the Jobs page to record updates for scheduled tickets.",
            "ticket"
        )

    elif ticket.status == "Closed":
        flash(
            "This ticket is closed, so no further notes can be added.",
            "ticket"
        )

    elif note:
        db.session.add(TicketLog(
            ticket_id=ticket.id,
            author=current_user.email,
            note=note
        ))

        db.session.commit()
        flash("Diagnostic note added.", "ticket")

    return redirect(url_for("ticket_list", ticket=ticket.id))


@app.route("/tickets/<int:ticket_id>/action", methods=["POST"])
@roles_required("manager", "engineer")
def ticket_action(ticket_id):
    ticket = db.get_or_404(Ticket, ticket_id)
    action = request.form.get("action")

    # Scheduled tickets have their own update process.
    if ticket.scheduled_at is not None:
        flash(
            "Scheduled tickets must be updated from the Jobs page.",
            "ticket"
        )

    elif ticket.status == "Closed":
        flash("This ticket is already closed.", "ticket")

    elif action == "escalate":
        if ticket.assigned_tier >= 3:
            flash("This ticket is already at Tier 3.", "ticket")

        else:
            ticket.assigned_tier += 1
            ticket.status = "Escalated"

            db.session.add(TicketLog(
                ticket_id=ticket.id,
                author=current_user.email,
                note=f"Ticket escalated to Tier {ticket.assigned_tier}."
            ))

            db.session.commit()

            flash(
                f"Ticket escalated to Tier {ticket.assigned_tier}.",
                "ticket"
            )

    elif action == "close":
        ticket.status = "Closed"

        db.session.add(TicketLog(
            ticket_id=ticket.id,
            author=current_user.email,
            note="Ticket closed."
        ))

        db.session.commit()
        flash("Ticket closed successfully.", "ticket")

    else:
        abort(400)

    return redirect(url_for("ticket_list", ticket=ticket.id))


# JOBS: SCHEDULED TICKETS

@app.route("/schedules")
@roles_required("manager", "engineer")
def schedules():
    if (
        current_user.role == "engineer"
        and current_user.engineer_level not in (2, 3)
    ):
        abort(403)

    search = request.args.get("search", "").strip()
    status = request.args.get("status", "")

    if current_user.role == "manager":
        query = Ticket.query.filter(
            Ticket.scheduled_at.isnot(None)
        )
    else:
        query = Ticket.query.filter_by(
            assigned_engineer_id=current_user.id
        ).filter(
            Ticket.scheduled_at.isnot(None)
        )

    if search:
        query = query.filter(db.or_(
            Ticket.customer.ilike(f"%{search}%"),
            Ticket.location.ilike(f"%{search}%"),
            Ticket.issue.ilike(f"%{search}%"),
            Ticket.equipment.ilike(f"%{search}%"),
            db.cast(Ticket.id, db.String).ilike(f"%{search}%")
        ))

    if status:
        query = query.filter_by(status=status)

    tickets = query.order_by(Ticket.scheduled_at.asc()).all()

    selected_id = request.args.get("ticket", type=int)
    selected_ticket = (
        db.session.get(Ticket, selected_id)
        if selected_id else None
    )

    if selected_ticket is not None:
        if (
            selected_ticket.scheduled_at is None
            or not can_access_scheduled_ticket(selected_ticket)
        ):
            abort(403)

    if selected_ticket is None and tickets:
        selected_ticket = tickets[0]

    engineers = []

    if current_user.role == "manager":
        engineers = User.query.filter(
            User.role == "engineer",
            User.engineer_level.in_([2, 3])
        ).order_by(
            User.engineer_level,
            User.email
        ).all()

    job_statuses = [
        "Scheduled",
        "In Progress",
        "Awaiting Parts",
        "Completed",
        "Cancelled",
        "Closed"
    ]

    return render_template(
        "schedules.html",
        jobs=tickets,
        selected_job=selected_ticket,
        search=search,
        selected_status=status,
        engineers=engineers,
        job_statuses=job_statuses
    )


@app.route("/jobs/create", methods=["POST"])
@roles_required("manager")
def create_job():
    customer = request.form.get("customer", "").strip()
    location = request.form.get("location", "").strip()
    description = request.form.get("description", "").strip()
    priority = request.form.get("priority", "")
    equipment = request.form.get("equipment", "").strip()
    technical_notes = request.form.get("technical_notes", "").strip()
    scheduled_value = request.form.get("scheduled_at", "")
    engineer_id = request.form.get(
        "assigned_engineer_id",
        type=int
    )

    if not all([
        customer,
        location,
        description,
        priority,
        equipment,
        scheduled_value,
        engineer_id
    ]):
        flash(
            "Please complete all required job fields.",
            "schedule"
        )
        return redirect(url_for("schedules"))

    if priority not in ["Low", "Medium", "High", "Critical"]:
        abort(400)

    try:
        scheduled_at = datetime.strptime(
            scheduled_value,
            "%Y-%m-%dT%H:%M"
        )
    except ValueError:
        flash(
            "Please enter a valid date and time.",
            "schedule"
        )
        return redirect(url_for("schedules"))

    engineer = db.session.get(User, engineer_id)

    if (
        engineer is None
        or engineer.role != "engineer"
        or engineer.engineer_level not in (2, 3)
    ):
        flash(
            "Please select a valid Tier 2 or Tier 3 engineer.",
            "schedule"
        )
        return redirect(url_for("schedules"))

    new_ticket = Ticket(
        customer=customer,
        issue=description,
        priority=priority,
        status="Scheduled",
        assigned_tier=engineer.engineer_level,
        location=location,
        equipment=equipment,
        scheduled_at=scheduled_at,
        assigned_engineer_id=engineer.id,
        created_by=current_user.email
    )

    db.session.add(new_ticket)
    db.session.flush()

    first_note = (
        f"Scheduled work created and assigned to {engineer.email}."
    )

    if technical_notes:
        first_note += (
            f" Initial technical information: {technical_notes}"
        )

    db.session.add(TicketLog(
        ticket_id=new_ticket.id,
        author=current_user.email,
        note=first_note
    ))

    db.session.commit()

    flash(
        f"Ticket #{new_ticket.id} has been created and scheduled.",
        "schedule"
    )

    return redirect(
        url_for("schedules", ticket=new_ticket.id)
    )


@app.route("/jobs/<int:job_id>/update", methods=["POST"])
@roles_required("manager", "engineer")
def update_job(job_id):
    ticket = db.get_or_404(Ticket, job_id)

    if (
        ticket.scheduled_at is None
        or not can_access_scheduled_ticket(ticket)
    ):
        abort(403)

    if (
        current_user.role == "engineer"
        and current_user.engineer_level not in (2, 3)
    ):
        abort(403)

    terminal_statuses = [
        "Completed",
        "Cancelled",
        "Closed"
    ]

    if ticket.status in terminal_statuses:
        flash(
            "This scheduled ticket is already finished and cannot be changed.",
            "schedule"
        )
        return redirect(
            url_for("schedules", ticket=ticket.id)
        )

    allowed_statuses = [
        "Scheduled",
        "In Progress",
        "Awaiting Parts",
        "Completed",
        "Cancelled",
        "Closed"
    ]

    new_status = request.form.get("status", ticket.status)
    note = request.form.get("note", "").strip()

    if new_status not in allowed_statuses:
        abort(400)

    changes = []

    if new_status != ticket.status:
        old_status = ticket.status
        ticket.status = new_status

        changes.append(
            f"Status changed from {old_status} to {new_status}."
        )

    if note:
        changes.append(note)

    if changes:
        db.session.add(TicketLog(
            ticket_id=ticket.id,
            author=current_user.email,
            note=" ".join(changes)
        ))

        db.session.commit()

        flash(
            "Ticket and scheduled work updated successfully.",
            "schedule"
        )
    else:
        flash("No changes were entered.", "schedule")

    return redirect(
        url_for("schedules", ticket=ticket.id)
    )


# ANALYTICS

@app.route("/analytics")
@roles_required("manager")
def analytics():
    tier = request.args.get("tier", "All tiers")

    valid_tiers = [
        "All tiers",
        "Tier 1",
        "Tier 2",
        "Tier 3"
    ]

    if tier not in valid_tiers:
        tier = "All tiers"

    query = Ticket.query

    if tier != "All tiers":
        tier_number = int(tier.split(" ")[1])
        query = query.filter_by(assigned_tier=tier_number)

    tickets = query.all()

    active_statuses = [
        "New",
        "Assigned",
        "Scheduled",
        "In Progress",
        "Awaiting Customer",
        "Awaiting Parts",
        "Escalated"
    ]

    active_count = sum(
        1 for ticket in tickets
        if ticket.status in active_statuses
    )

    # These performance figures are demonstration values.
    # Ticket totals and bottleneck counts are calculated from the database.
    performance_data = {
        "All tiers": {
            "sla": "94.8%",
            "sla_target": "Target: 95%",
            "fix": "4.2 hrs",
            "fix_target": "Target: under 4 hrs"
        },
        "Tier 1": {
            "sla": "96.2%",
            "sla_target": "Target: 95%",
            "fix": "2.1 hrs",
            "fix_target": "Target: under 4 hrs"
        },
        "Tier 2": {
            "sla": "93.5%",
            "sla_target": "Target: 95%",
            "fix": "4.8 hrs",
            "fix_target": "Target: under 4 hrs"
        },
        "Tier 3": {
            "sla": "91.7%",
            "sla_target": "Target: 95%",
            "fix": "7.3 hrs",
            "fix_target": "Target: under 4 hrs"
        }
    }

    data = performance_data[tier]
    data["active"] = str(active_count)

    bottlenecks = [
        {
            "name": "Awaiting Customer Response",
            "description": "Requests waiting for further information.",
            "count": sum(
                1 for ticket in tickets
                if ticket.status == "Awaiting Customer"
            )
        },
        {
            "name": "Escalation Queue",
            "description": "Requests requiring specialist assistance.",
            "count": sum(
                1 for ticket in tickets
                if ticket.status == "Escalated"
            )
        },
        {
            "name": "New Requests",
            "description": "New requests waiting to be assigned.",
            "count": sum(
                1 for ticket in tickets
                if ticket.status == "New"
            )
        }
    ]

    return render_template(
        "analytics.html",
        tier=tier,
        data=data,
        bottlenecks=bottlenecks
    )


# KNOWLEDGE BASE AND TECHNICAL INFORMATION

@app.route("/knowledge-base")
@roles_required("manager", "engineer")
def knowledge_base():
    return render_template("knowledge_base.html")


@app.route("/technical-information")
@roles_required("manager", "engineer")
def technical_information():
    if (
        current_user.role == "engineer"
        and current_user.engineer_level != 3
    ):
        abort(403)

    return render_template("technical_information.html")


# CLIENT PORTAL

@app.route("/client")
@roles_required("client")
def client_portal():
    # The demo client account displays the four original example requests.
    # A real deployment would associate tickets with a specific client account.
    example_ids = [1251, 3551, 3681, 4921]

    tickets = Ticket.query.filter(
        Ticket.id.in_(example_ids)
    ).order_by(Ticket.id).all()

    return render_template(
        "client.html",
        tickets=tickets
    )


# LOGIN AND LOGOUT

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        if current_user.role == "client":
            return redirect(url_for("client_portal"))

        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()

        if user and user.check_password(password):
            login_user(user)

            if user.role == "client":
                return redirect(url_for("client_portal"))

            return redirect(url_for("dashboard"))

        flash(
            "Invalid email or password.",
            "auth"
        )

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


# DATABASE SETUP AND SAFE SCHEMA UPDATE

def add_missing_ticket_columns():
    existing = {
        column["name"]
        for column in db.inspect(db.engine).get_columns("ticket")
    }

    additions = {
        "location": "VARCHAR(200)",
        "equipment": "VARCHAR(150)",
        "scheduled_at": "DATETIME",
        "assigned_engineer_id": "INTEGER REFERENCES user(id)",
        "created_by": "VARCHAR(120)",
        "created_at": "DATETIME",
        "source_job_id": "INTEGER"
    }

    with db.engine.begin() as connection:
        for name, sql_type in additions.items():
            if name not in existing:
                connection.exec_driver_sql(
                    f"ALTER TABLE ticket ADD COLUMN {name} {sql_type}"
                )

        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_ticket_source_job_id "
            "ON ticket (source_job_id) "
            "WHERE source_job_id IS NOT NULL"
        )


def get_old_value(row, columns, name, default=None):
    if name in columns:
        return row[name]

    return default


def convert_to_datetime(value):
    if not value:
        return None

    if isinstance(value, datetime):
        return value

    return datetime.fromisoformat(str(value))


def migrate_old_jobs():
    # Older versions stored scheduled work in separate job/job_log tables.
    inspector = db.inspect(db.engine)
    table_names = inspector.get_table_names()

    if "job" not in table_names:
        return

    old_jobs = db.session.execute(
        db.text("SELECT * FROM job ORDER BY id")
    ).mappings().all()

    job_columns = {
        column["name"]
        for column in inspector.get_columns("job")
    }

    has_job_logs = "job_log" in table_names

    for old in old_jobs:
        old_id = old["id"]

        # Prevent the same old job from being migrated more than once.
        existing_ticket = Ticket.query.filter_by(
            source_job_id=old_id
        ).first()

        if existing_ticket:
            continue

        engineer_id = get_old_value(
            old,
            job_columns,
            "assigned_engineer_id"
        )

        engineer = (
            db.session.get(User, engineer_id)
            if engineer_id else None
        )

        if engineer is None:
            engineer_id = None
            tier = 2
        else:
            tier = engineer.engineer_level or 2

        created_at = convert_to_datetime(
            get_old_value(
                old,
                job_columns,
                "created_at"
            )
        )

        scheduled_at = convert_to_datetime(
            get_old_value(
                old,
                job_columns,
                "scheduled_at"
            )
        )

        customer = get_old_value(
            old,
            job_columns,
            "customer",
            "Unknown customer"
        )

        description = get_old_value(
            old,
            job_columns,
            "description"
        )

        if not description:
            description = get_old_value(
                old,
                job_columns,
                "issue",
                "Transferred scheduled work"
            )

        priority = get_old_value(
            old,
            job_columns,
            "priority",
            "Medium"
        )

        status = get_old_value(
            old,
            job_columns,
            "status",
            "Scheduled"
        )

        location = get_old_value(
            old,
            job_columns,
            "location"
        )

        equipment = get_old_value(
            old,
            job_columns,
            "equipment"
        )

        created_by = get_old_value(
            old,
            job_columns,
            "created_by",
            "System"
        )

        new_ticket = Ticket(
            customer=customer or "Unknown customer",
            issue=description or "Transferred scheduled work",
            priority=priority or "Medium",
            status=status or "Scheduled",
            assigned_tier=tier,
            location=location,
            equipment=equipment,
            scheduled_at=scheduled_at,
            assigned_engineer_id=engineer_id,
            created_by=created_by or "System",
            created_at=created_at or datetime.utcnow(),
            source_job_id=old_id
        )

        db.session.add(new_ticket)
        db.session.flush()

        technical_notes = get_old_value(
            old,
            job_columns,
            "technical_notes"
        )

        if technical_notes:
            db.session.add(TicketLog(
                ticket_id=new_ticket.id,
                author="System",
                note=f"Initial technical information: {technical_notes}"
            ))

        if has_job_logs:
            log_columns = {
                column["name"]
                for column in inspector.get_columns("job_log")
            }

            logs = db.session.execute(
                db.text(
                    "SELECT * FROM job_log "
                    "WHERE job_id = :job_id "
                    "ORDER BY created_at"
                ),
                {"job_id": old_id}
            ).mappings().all()

            for old_log in logs:
                log_date = convert_to_datetime(
                    get_old_value(
                        old_log,
                        log_columns,
                        "created_at"
                    )
                )

                author = get_old_value(
                    old_log,
                    log_columns,
                    "author",
                    "System"
                )

                note = get_old_value(
                    old_log,
                    log_columns,
                    "note",
                    "Previous job update."
                )

                db.session.add(TicketLog(
                    ticket_id=new_ticket.id,
                    author=author or "System",
                    note=note or "Previous job update.",
                    created_at=log_date or datetime.utcnow()
                ))

        db.session.add(TicketLog(
            ticket_id=new_ticket.id,
            author="System",
            note=(
                f"Previous scheduled job #{old_id} "
                "was transferred into the ticket system."
            )
        ))

    db.session.commit()


def initialise_database():
    with app.app_context():
        Path(app.instance_path).mkdir(
            parents=True,
            exist_ok=True
        )

        db.create_all()
        add_missing_ticket_columns()

        # DEMONSTRATION ACCOUNTS

        demo_users = [
            (
                "manager@netheret.test",
                "ManagerDemo123!",
                "manager",
                None
            ),
            (
                "client@netheret.test",
                "ClientDemo123!",
                "client",
                None
            ),
            (
                "engineer1@netheret.test",
                "Engineer1Demo123!",
                "engineer",
                1
            ),
            (
                "engineer2@netheret.test",
                "Engineer2Demo123!",
                "engineer",
                2
            ),
            (
                "engineer3@netheret.test",
                "Engineer3Demo123!",
                "engineer",
                3
            )
        ]

        for email, password, role, level in demo_users:
            if not User.query.filter_by(email=email).first():
                user = User(
                    email=email,
                    role=role,
                    engineer_level=level
                )

                user.set_password(password)
                db.session.add(user)

        db.session.commit()

        # EXAMPLE SUPPORT TICKETS

        example_tickets = [
            (1251, "Example Company", "Unable to access email.", "High", "In Progress", 1),
            (3551, "Northwood Ltd", "Printer not responding.", "Medium", "New", 1),
            (3681, "Westfield Office", "Computer running slow.", "Low", "Resolved", 1),
            (4921, "Apex Corporation", "VPN disconnects repeatedly.", "High", "In Progress", 2),
            (5001, "Greenfield Services", "Unable to connect to shared drive.", "Medium", "Assigned", 1),
            (5002, "Brightstar Finance", "Outlook will not open.", "High", "New", 1),
            (5003, "Oakwood Legal", "Laptop battery not charging.", "Medium", "In Progress", 2),
            (5004, "Pioneer Retail", "Forgotten account password.", "Low", "Resolved", 1),
            (5005, "Westbridge College", "Slow internet connection.", "High", "Escalated", 2),
            (5006, "Summit Design", "Monitor displaying no signal.", "Medium", "New", 1),
            (5007, "Harbour Medical", "MFA authentication failure.", "High", "Awaiting Customer", 2),
            (5008, "Cedar Accounting", "Windows update failed.", "Medium", "In Progress", 2),
            (5009, "Redwood Logistics", "Unable to print invoices.", "Low", "Assigned", 1),
            (5010, "Silverline Media", "Suspicious login notification.", "Critical", "Escalated", 3),
            (5011, "Bluewater Hotels", "Shared mailbox access required.", "Low", "New", 1),
            (5012, "Maple Construction", "Computer repeatedly restarts.", "High", "In Progress", 2),
            (5013, "Clearview Studios", "Files missing from network folder.", "Critical", "Assigned", 3),
            (5014, "Meadowbrook Care", "Keyboard keys not responding.", "Low", "Resolved", 1),
            (5015, "Kingsway Travel", "VPN connection fails outside office.", "High", "Awaiting Customer", 2),
            (5016, "Ashford Engineering", "Server storage running low.", "Critical", "In Progress", 3),
            (5017, "Willow Finance", "New employee account setup.", "Medium", "New", 1),
            (5018, "Parkside Retail", "Teams microphone not detected.", "Low", "Assigned", 1),
            (5019, "Northstar Architects", "Database connection timeout.", "High", "Escalated", 3),
            (5020, "Elmwood Services", "Request for software installation.", "Low", "Closed", 1),
            (5021, "Crown Property Group", "Network drive disconnecting.", "Medium", "In Progress", 2),
            (5022, "Lakeside Education", "Email attachments not downloading.", "Medium", "New", 1),
            (5023, "Orchard Foods", "Workstation overheating.", "High", "Assigned", 2),
            (5024, "Beacon Insurance", "Access denied to finance folder.", "High", "Awaiting Customer", 2)
        ]

        for ticket_data in example_tickets:
            (
                ticket_id,
                customer,
                issue,
                priority,
                status,
                tier
            ) = ticket_data

            if db.session.get(Ticket, ticket_id) is None:
                db.session.add(Ticket(
                    id=ticket_id,
                    customer=customer,
                    issue=issue,
                    priority=priority,
                    status=status,
                    assigned_tier=tier
                ))

        db.session.commit()

        # TRANSFER OLD JOBS BEFORE ADDING EXAMPLE SCHEDULED TICKETS.

        migrate_old_jobs()

        if Ticket.query.filter(
            Ticket.scheduled_at.isnot(None)
        ).count() == 0:

            engineer2 = User.query.filter_by(
                email="engineer2@netheret.test"
            ).first()

            engineer3 = User.query.filter_by(
                email="engineer3@netheret.test"
            ).first()

            now = datetime.utcnow().replace(
                second=0,
                microsecond=0
            )

            samples = [
                (
                    "Oakwood Legal",
                    "Investigate repeated laptop shutdowns.",
                    "High",
                    "London Office",
                    "Dell Latitude laptop",
                    now + timedelta(days=1, hours=2),
                    "Scheduled",
                    engineer2,
                    "Check battery health, power settings and event logs."
                ),
                (
                    "Ashford Engineering",
                    "Investigate low server storage capacity.",
                    "Critical",
                    "Manchester Site",
                    "File server",
                    now + timedelta(days=1, hours=4),
                    "In Progress",
                    engineer3,
                    "Review storage usage and identify safe areas for cleanup."
                ),
                (
                    "Crown Property Group",
                    "Resolve intermittent network drive disconnections.",
                    "Medium",
                    "Birmingham Office",
                    "Network storage",
                    now + timedelta(days=2),
                    "Scheduled",
                    engineer2,
                    "Check network connectivity and mapped drive configuration."
                ),
                (
                    "Northstar Architects",
                    "Investigate database connection timeouts.",
                    "High",
                    "Leeds Office",
                    "Database server",
                    now + timedelta(days=3),
                    "Scheduled",
                    engineer3,
                    "Review server logs, connection limits and network latency."
                )
            ]

            for sample in samples:
                (
                    customer,
                    issue,
                    priority,
                    location,
                    equipment,
                    scheduled_at,
                    status,
                    engineer,
                    notes
                ) = sample

                if engineer is None:
                    continue

                ticket = Ticket(
                    customer=customer,
                    issue=issue,
                    priority=priority,
                    status=status,
                    assigned_tier=engineer.engineer_level,
                    location=location,
                    equipment=equipment,
                    scheduled_at=scheduled_at,
                    assigned_engineer_id=engineer.id,
                    created_by="System"
                )

                db.session.add(ticket)
                db.session.flush()

                db.session.add(TicketLog(
                    ticket_id=ticket.id,
                    author="System",
                    note=(
                        f"Example scheduled ticket assigned to "
                        f"{engineer.email}. "
                        f"Initial technical information: {notes}"
                    )
                ))

            db.session.commit()

        print("Database initialised.")
        print("Tickets:", Ticket.query.count())
        print("Users:", User.query.count())
        print("Ticket logs:", TicketLog.query.count())
        print(
            "Scheduled tickets:",
            Ticket.query.filter(
                Ticket.scheduled_at.isnot(None)
            ).count()
        )


initialise_database()


if __name__ == "__main__":
    app.run(debug=True)