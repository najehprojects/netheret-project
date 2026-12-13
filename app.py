import os
from pathlib import Path
from functools import wraps
from datetime import datetime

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


app = Flask(__name__)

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
        db.Integer,
        db.ForeignKey("ticket.id"),
        nullable=False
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


# DASHBOARD

@app.route("/")
@roles_required("manager", "engineer")
def dashboard():
    tickets = Ticket.query.all()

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
        query = query.filter(
            db.or_(
                Ticket.issue.ilike(f"%{search}%"),
                Ticket.customer.ilike(f"%{search}%"),
                db.cast(Ticket.id, db.String).ilike(f"%{search}%")
            )
        )

    if status:
        query = query.filter_by(status=status)

    if priority:
        query = query.filter_by(priority=priority)

    tickets = query.order_by(Ticket.id.desc()).all()

    selected_id = request.args.get("ticket", type=int)
    selected_ticket = db.session.get(Ticket, selected_id) if selected_id else None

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


# ADD A DIAGNOSTIC NOTE

@app.route("/tickets/<int:ticket_id>/note", methods=["POST"])
@roles_required("manager", "engineer")
def add_ticket_note(ticket_id):
    ticket = db.get_or_404(Ticket, ticket_id)
    note = request.form.get("note", "").strip()

    if note:
        new_log = TicketLog(
            ticket_id=ticket.id,
            author=current_user.email,
            note=note
        )

        db.session.add(new_log)
        db.session.commit()

        flash("Diagnostic note added.", "ticket")

    return redirect(url_for("ticket_list", ticket=ticket.id))


# ESCALATE OR CLOSE A TICKET

@app.route("/tickets/<int:ticket_id>/action", methods=["POST"])
@roles_required("manager", "engineer")
def ticket_action(ticket_id):
    ticket = db.get_or_404(Ticket, ticket_id)
    action = request.form.get("action")

    if ticket.status == "Closed":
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


# ANALYTICS

@app.route("/analytics")
@roles_required("manager")
def analytics():
    tier = request.args.get("tier", "All tiers")

    analytics_data = {
        "All tiers": {
            "sla": "94.8%",
            "sla_target": "Target: 95%",
            "fix": "4.2 hrs",
            "fix_target": "Target: under 4 hrs",
            "active": "28"
        },
        "Tier 1": {
            "sla": "96.2%",
            "sla_target": "Target: 95%",
            "fix": "2.1 hrs",
            "fix_target": "Target: under 4 hrs",
            "active": "12"
        },
        "Tier 2": {
            "sla": "93.5%",
            "sla_target": "Target: 95%",
            "fix": "4.8 hrs",
            "fix_target": "Target: under 4 hrs",
            "active": "10"
        },
        "Tier 3": {
            "sla": "91.7%",
            "sla_target": "Target: 95%",
            "fix": "7.3 hrs",
            "fix_target": "Target: under 4 hrs",
            "active": "6"
        }
    }

    if tier not in analytics_data:
        tier = "All tiers"

    return render_template(
        "analytics.html",
        tier=tier,
        data=analytics_data[tier]
    )


# KNOWLEDGE BASE

@app.route("/knowledge-base")
@roles_required("manager", "engineer")
def knowledge_base():
    return render_template("knowledge_base.html")


# TECHNICAL INFORMATION

@app.route("/technical-information")
@roles_required("manager", "engineer")
def technical_information():
    if current_user.role == "engineer" and current_user.engineer_level != 3:
        abort(403)

    return render_template("technical_information.html")


# CLIENT PORTAL

@app.route("/client")
@roles_required("client")
def client_portal():
    return render_template("client.html")


# LOGIN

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

        flash("Invalid email or password.", "auth")

    return render_template("login.html")


# LOGOUT

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


# DATABASE INITIALISATION

def initialise_database():
    with app.app_context():
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)

        db.create_all()

        # Add the new tier column to older databases.
        columns = [
            column["name"]
            for column in db.inspect(db.engine).get_columns("ticket")
        ]

        if "assigned_tier" not in columns:
            with db.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE ticket "
                    "ADD COLUMN assigned_tier INTEGER NOT NULL DEFAULT 1"
                )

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
            ticket_id, customer, issue, priority, status, tier = ticket_data

            existing_ticket = db.session.get(Ticket, ticket_id)

            if existing_ticket is None:
                db.session.add(Ticket(
                    id=ticket_id,
                    customer=customer,
                    issue=issue,
                    priority=priority,
                    status=status,
                    assigned_tier=tier
                ))

        demo_users = [
            {
                "email": "manager@netheret.test",
                "password": "ManagerDemo123!",
                "role": "manager",
                "level": None
            },
            {
                "email": "client@netheret.test",
                "password": "ClientDemo123!",
                "role": "client",
                "level": None
            },
            {
                "email": "engineer1@netheret.test",
                "password": "Engineer1Demo123!",
                "role": "engineer",
                "level": 1
            },
            {
                "email": "engineer2@netheret.test",
                "password": "Engineer2Demo123!",
                "role": "engineer",
                "level": 2
            },
            {
                "email": "engineer3@netheret.test",
                "password": "Engineer3Demo123!",
                "role": "engineer",
                "level": 3
            }
        ]

        for account in demo_users:
            existing_user = User.query.filter_by(
                email=account["email"]
            ).first()

            if existing_user is None:
                new_user = User(
                    email=account["email"],
                    role=account["role"],
                    engineer_level=account["level"]
                )

                new_user.set_password(account["password"])
                db.session.add(new_user)

        db.session.commit()

        print("Database initialised.")
        print("Tickets:", Ticket.query.count())
        print("Users:", User.query.count())
        print("Ticket logs:", TicketLog.query.count())


initialise_database()


if __name__ == "__main__":
    app.run(debug=True)