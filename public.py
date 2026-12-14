"""Public site: what anyone sees before logging in. Prices are never shown
here — they're per-customer, so the catalog only shows what's carried."""
from __future__ import annotations

from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import mailer
from auth import current_user, log_in
from models import ContactMessage, Product, User, db

bp = Blueprint("public", __name__)

# Same industries the homepage lists, in the same order — used by the
# Contact us form. "Other" reveals a free-text box.
BUSINESS_TYPES = (
    "Office park / commercial building", "School / university", "Hospital / healthcare",
    "Nursing home / senior living", "Hotel", "Real estate / property management",
    "Janitorial contractor", "Child care", "Bar / restaurant",
)


def _business_type_from_form() -> str | None:
    """The dropdown's value, or "Other: <what they typed>" when they chose
    Other — so staff see the real industry, not just "Other"."""
    choice = request.form.get("business_type", "").strip()
    if choice == "Other":
        typed = request.form.get("business_type_other", "").strip()[:80]
        return f"Other: {typed}" if typed else "Other"
    return choice if choice in BUSINESS_TYPES else None


def _categories() -> list[str]:
    rows = db.session.query(Product.category).filter(Product.active.is_(True)).distinct().all()
    return sorted(c for (c,) in rows if c)


def selected_categories() -> list[str]:
    """Categories ticked in the catalog filter (?category=A&category=B)."""
    return [c for c in dict.fromkeys(request.args.getlist("category")) if c]


def _category_counts() -> list[tuple[str, int]]:
    """(category, number of active products), for the catalog filter."""
    rows = (db.session.query(Product.category, db.func.count(Product.id))
            .filter(Product.active.is_(True), Product.category.isnot(None))
            .group_by(Product.category).all())
    return sorted((c, n) for c, n in rows if c)


@bp.route("/")
def home():
    return render_template("public/home.html", categories=_categories())


@bp.route("/products")
def products():
    selected = selected_categories()
    q = request.args.get("q", "").strip()
    query = Product.query.filter_by(active=True)
    if selected:
        query = query.filter(Product.category.in_(selected))
    if q:
        like = f"%{q}%"
        query = query.filter(db.or_(Product.name.ilike(like), Product.sku.ilike(like), Product.brand.ilike(like)))
    return render_template(
        "public/products.html", products=query.order_by(Product.category, Product.name).all(),
        categories=_category_counts(), selected=selected, q=q,
        total=Product.query.filter_by(active=True).count(),
    )


@bp.route("/products/<int:product_id>")
def product_detail(product_id):
    """One product: photo, full description, and — for a logged-in customer
    — their own price and an Add button. Visitors see no prices."""
    product = Product.query.filter_by(id=product_id, active=True).first_or_404()
    user = current_user()
    tiers = None
    if user and not user.is_admin and user.customer and user.customer.active:
        from pricing import PriceBook
        tiers = PriceBook(user.customer, [product]).tiers(product)
    return render_template("public/product_detail.html", product=product, tiers=tiers)


@bp.route("/open-an-account")
def open_account():
    # Accounts are invite-only (staff create them in the backend); this old
    # public form address now just points people to Contact us.
    return redirect(url_for("public.contact"), code=301)


@bp.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in ("name", "organization", "email", "phone", "message")}
        form["industry"] = _business_type_from_form()
        if not form["name"] or "@" not in form["email"] or not form["message"]:
            flash("Please enter your name, a valid email, and a message.")
            return render_template("public/contact.html", form=form, business_types=BUSINESS_TYPES)
        message = ContactMessage(**{k: v or None for k, v in form.items()})
        db.session.add(message)
        db.session.commit()
        mailer.notify_contact_message(message)
        return render_template("public/contact_thanks.html", form=form)
    return render_template("public/contact.html", form={}, business_types=BUSINESS_TYPES)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(_home_for(current_user()))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = User.query.filter_by(email=email).first()
        if user and user.active and user.check_password(request.form.get("password", "")):
            log_in(user)
            next_url = request.args.get("next", "")
            # Only follow same-site paths, never an absolute URL someone put in the link.
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(_home_for(user))
        flash("That email and password don't match an active account.")
    return render_template("public/login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("public.home"))


@bp.route("/set-password/<token>", methods=["GET", "POST"])
def set_password(token):
    """One-time link from an invite or password reset (created by staff)."""
    user = User.query.filter_by(invite_token=token).first()
    if not user or not user.invite_expires_at or user.invite_expires_at < datetime.utcnow():
        return render_template("public/set_password.html", invalid=True), 404
    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) < 8:
            flash("Use at least 8 characters.")
        elif password != request.form.get("confirm", ""):
            flash("The two passwords don't match.")
        else:
            user.set_password(password)
            user.invite_token = None
            user.invite_expires_at = None
            db.session.commit()
            log_in(user)
            flash("Password set — you're logged in.")
            return redirect(_home_for(user))
    return render_template("public/set_password.html", invalid=False, user=user)


def _home_for(user: User) -> str:
    return url_for("admin.dashboard") if user.is_admin else url_for("portal.catalog")
