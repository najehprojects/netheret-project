import os
from pathlib import Path
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, flash, abort
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user,
    logout_user, login_required, current_user
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash


app = Flask(__name__)

# App configuration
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


# Ticket information
class Ticket(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer = db.Column(db.String(100), nullable=False)
    issue = db.Column(db.String(255), nullable=False)
    priority = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(30), nullable=False)


# User accounts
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


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# Check which account types can access a page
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


# Main dashboard
@app.route("/")
@roles_required("manager", "engineer")
def dashboard():
    tickets = Ticket.query.all()
    return render_template("dashboard.html", tickets=tickets)


# Ticket list
@app.route("/tickets")
@roles_required("manager", "engineer")
def ticket_list():
    tickets = Ticket.query.all()
    return render_template("tickets.html", tickets=tickets)


# Login page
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

        flash("Invalid email or password.")

    return render_template("login.html")


# Log out of the account
@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


# Client page
@app.route("/client")
@roles_required("client")
def client_portal():
    return render_template("client.html")


# Set up the database and add example tickets

def initialise_database():
    with app.app_context():
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)

        # Create any database tables that don't exist
        db.create_all()

        # Add example tickets if there aren't any
        if Ticket.query.count() == 0:
            example_tickets = [
                Ticket(
                    id=1251,
                    customer="Example Company",
                    issue="Unable to access email.",
                    priority="High",
                    status="In Progress"
                ),
                Ticket(
                    id=3551,
                    customer="Northwood Ltd",
                    issue="Printer not responding.",
                    priority="Medium",
                    status="New"
                ),
                Ticket(
                    id=3681,
                    customer="Westfield Office",
                    issue="Computer running slow.",
                    priority="Low",
                    status="Resolved"
                ),
                Ticket(
                    id=4921,
                    customer="Apex Corporation",
                    issue="VPN Disconnect.",
                    priority="High",
                    status="In Progress"
                )
            ]

            db.session.add_all(example_tickets)

        # Example accounts for testing different permissions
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

        # Save the new tickets and accounts
        db.session.commit()

        print("Database initialised.")
        print("Tickets:", Ticket.query.count())
        print("Users:", User.query.count())



initialise_database()


if __name__ == "__main__":
    app.run(debug=True)