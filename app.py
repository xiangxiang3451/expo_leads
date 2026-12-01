import os
from pathlib import Path

from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_wtf.csrf import CSRFProtect

import db


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)

app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY"),
    DATABASE=str(BASE_DIR / "data" / "leads.sqlite3"),
)

if not app.config["SECRET_KEY"]:
    raise RuntimeError("Set SECRET_KEY in the .env file in the project root.")

CSRFProtect(app)
db.init_app(app)

STATUS_LABELS = {
    "pending": "Awaiting Contact",
    "contacted": "Contacted",
    "quoted": "Quote Sent",
}


@app.context_processor
def template_variables():
    """Make follow-up status labels available to all templates."""
    return {"status_labels": STATUS_LABELS}


def get_lead_or_404(lead_id):
    """Fetch a lead by ID or return a 404 error if it does not exist."""
    lead = db.get_db().execute(
        "SELECT * FROM leads WHERE id = ?",
        (lead_id,),
    ).fetchone()

    if lead is None:
        abort(404)

    return lead


def read_lead_form():
    """Read and validate the form used to create or edit a lead."""
    lead = {}
    errors = []

    for field, label, limit in (
        ("company", "Company Name", 200),
        ("contact", "Contact Name", 200),
        ("product", "Product Requirements", 2000),
    ):
        value = request.form.get(field, "").strip()
        lead[field] = value

        if not value:
            errors.append(f"Please fill in the {label} field.")
        elif len(value) > limit:
            errors.append(f"Use no more than {limit} characters for {label}.")

    lead["status"] = request.form.get("status", "")

    if lead["status"] not in STATUS_LABELS:
        errors.append("Please select a valid follow-up status.")

    return lead, errors


@app.get("/")
def leads_page():
    """Show leads filtered by product requirements and follow-up status."""
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")

    if status and status not in STATUS_LABELS:
        abort(400, description="Invalid follow-up status.")

    connection = db.get_db()

    leads = connection.execute(
        """
        SELECT * FROM leads
        WHERE instr(product, ?) > 0
          AND (? = '' OR status = ?)
        ORDER BY id DESC
        """,
        (q, status, status),
    ).fetchall()

    # Count all leads by status, regardless of the active filters.
    counts = {value: 0 for value in STATUS_LABELS}

    rows = connection.execute(
        """
        SELECT status, COUNT(*) AS amount
        FROM leads
        GROUP BY status
        """
    ).fetchall()

    for row in rows:
        counts[row["status"]] = row["amount"]

    counts["total"] = sum(counts.values())

    return render_template(
        "leads.html",
        leads=leads,
        counts=counts,
        q=q,
        selected_status=status,
    )


@app.route("/leads/new", methods=["GET", "POST"])
def create_lead_page():
    """Display the new lead form and save a valid submission."""
    lead = {
        "company": "",
        "contact": "",
        "product": "",
        "status": "pending",
    }
    errors = []

    if request.method == "POST":
        lead, errors = read_lead_form()

        if not errors:
            with db.get_db() as connection:
                connection.execute(
                    """
                    INSERT INTO leads (company, contact, product, status)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        lead["company"],
                        lead["contact"],
                        lead["product"],
                        lead["status"],
                    ),
                )

            flash("Lead added.", "success")
            return redirect(url_for("leads_page"), code=303)

    return render_template(
        "lead_edit.html",
        lead=lead,
        errors=errors,
        title="Add Lead",
    ), (400 if errors else 200)


@app.route("/leads/<int:lead_id>/edit", methods=["GET", "POST"])
def edit_lead_page(lead_id):
    """Display the edit form and save changes to the lead."""
    lead = get_lead_or_404(lead_id)
    errors = []

    if request.method == "POST":
        lead, errors = read_lead_form()

        if not errors:
            with db.get_db() as connection:
                cursor = connection.execute(
                    """
                    UPDATE leads
                    SET company = ?,
                        contact = ?,
                        product = ?,
                        status = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        lead["company"],
                        lead["contact"],
                        lead["product"],
                        lead["status"],
                        lead_id,
                    ),
                )

                if cursor.rowcount == 0:
                    abort(404)

            flash("Lead updated.", "success")
            return redirect(url_for("leads_page"), code=303)

    return render_template(
        "lead_edit.html",
        lead=lead,
        errors=errors,
        title="Edit Lead",
    ), (400 if errors else 200)


@app.post("/leads/<int:lead_id>/delete")
def delete_lead(lead_id):
    """Delete the lead with the given ID."""
    with db.get_db() as connection:
        cursor = connection.execute(
            "DELETE FROM leads WHERE id = ?",
            (lead_id,),
        )

        if cursor.rowcount == 0:
            abort(404)

    flash("Lead deleted.", "success")
    return redirect(url_for("leads_page"), code=303)


if __name__ == "__main__":
    app.run()