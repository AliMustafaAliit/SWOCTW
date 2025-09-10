"""
Flask app: AI/EPS -> JPG @254 DPI (~100 px/cm => 10,000 px/cm²), black/white area counting,
auth + email verification, and (optional) admin panel.

- Uses 'whiteness_level' 1..128 from UI (maps to threshold internally)
- Email verification using itsdangerous tokens (48h)
- If SMTP env configured -> sends real emails; otherwise prints verify link in console
- Flask-Migrate is wired; DO NOT call db.create_all() (use migrations)
- Flask 3.x safe: use CLI `flask seed-admin` to create admin from env
"""

import os
import io
import uuid
import base64
import logging
import subprocess
import time
from functools import wraps
from datetime import datetime

import numpy as np
from PIL import Image

from flask import (
    Flask, request, render_template, jsonify,
    redirect, url_for, flash, abort
)
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import (
    LoginManager, UserMixin, login_user, login_required,
    logout_user, current_user
)
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import text

# Optional email
try:
    from flask_mail import Mail, Message
    HAS_MAIL = True
except Exception:
    HAS_MAIL = False

from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
import click

# ---------- App & Config ----------
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DEFAULT_DB = "sqlite:///" + os.path.join(BASE_DIR, "app.db")

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY", "dev-secret-change-me"),
    SQLALCHEMY_DATABASE_URI=os.getenv("DATABASE_URL", DEFAULT_DB),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,

    # ==== Mail config (set these to enable real emails) ====
    MAIL_SERVER=os.getenv("MAIL_SERVER"),
    MAIL_PORT=int(os.getenv("MAIL_PORT", "587")),
    MAIL_USE_TLS=os.getenv("MAIL_USE_TLS", "1") in ("1", "true", "True"),
    MAIL_USE_SSL=os.getenv("MAIL_USE_SSL", "0") in ("1", "true", "True"),
    MAIL_USERNAME=os.getenv("MAIL_USERNAME"),
    MAIL_PASSWORD=os.getenv("MAIL_PASSWORD"),
    MAIL_DEFAULT_SENDER=os.getenv("MAIL_DEFAULT_SENDER", os.getenv("MAIL_USERNAME")),
)

# Cache-busting helper available to Jinja
def asset_ver(path: str) -> int:
    try:
        full = os.path.join(app.static_folder, path)
        return int(os.path.getmtime(full))
    except Exception:
        return int(time.time())

app.jinja_env.globals['asset_ver'] = asset_ver

# ---- DB / Migrate / Login (ORDER MATTERS) ----
db = SQLAlchemy(app)
migrate = Migrate(app, db)   # enables `flask db` commands
login_manager = LoginManager(app)
login_manager.login_view = "login"

# itsdangerous serializer for email verification
SECURITY_SALT = os.getenv("SECURITY_SALT", "email-verify-salt")
serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"] + SECURITY_SALT)

# Optional Mail
mail = Mail(app) if HAS_MAIL and app.config.get("MAIL_SERVER") else None

# ---------- Files / Constants ----------
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
CONVERTED_IMAGES_FOLDER = os.path.join(BASE_DIR, "converted_images")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(CONVERTED_IMAGES_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["CONVERTED_IMAGES_FOLDER"] = CONVERTED_IMAGES_FOLDER

# Pixel density target
DPI = 254
PIXELS_PER_CM_SQUARED = 10_000
ALLOWED = {".ai", ".eps"}

# Default luminance threshold (internal fallback; UI now uses whiteness_level 1..128)
THRESHOLD = 128

# ---------- Models ----------
class User(db.Model, UserMixin):
    __tablename__ = "user"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)

    # server_default lets Alembic backfill existing rows
    is_verified = db.Column(db.Boolean, nullable=False, default=False, server_default=text("0"))
    verified_at = db.Column(db.DateTime, nullable=True)
    verification_sent_at = db.Column(db.DateTime, nullable=True)
    subscription_status = db.Column(db.String(50), nullable=False, default="free", server_default=text("'free'"))
    is_admin = db.Column(db.Boolean, nullable=False, default=False, server_default=text("0"))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, server_default=text("(CURRENT_TIMESTAMP)"))

    def set_password(self, pwd: str):
        self.password_hash = generate_password_hash(pwd)

    def check_password(self, pwd: str) -> bool:
        return check_password_hash(self.password_hash, pwd)


@login_manager.user_loader
def load_user(user_id):
    try:
        return User.query.get(int(user_id))
    except Exception:
        return None

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not getattr(current_user, "is_admin", False):
            abort(403)
        return fn(*args, **kwargs)
    return wrapper

def ensure_admin_from_env():
    """
    Create/update an admin user from env:
      ADMIN_EMAIL, ADMIN_PASSWORD
    Call via CLI: `flask seed-admin` (after migrations).
    """
    email = os.getenv("ADMIN_EMAIL")
    password = os.getenv("ADMIN_PASSWORD")
    if not email or not password:
        return
    email = email.strip().lower()
    existing = User.query.filter_by(email=email).first()
    if existing:
        updated = False
        if not existing.is_admin:
            existing.is_admin = True
            updated = True
        if not existing.is_verified:
            existing.is_verified = True
            existing.verified_at = datetime.utcnow()
            updated = True
        if updated:
            db.session.commit()
        return
    u = User(email=email, is_admin=True, subscription_status="active", is_verified=True, verified_at=datetime.utcnow())
    u.set_password(password)
    db.session.add(u)
    db.session.commit()
    logging.info("Admin user ensured from env: %s", email)

# ---------- Email helpers ----------
def generate_verify_token(user: User) -> str:
    return serializer.dumps({"uid": user.id, "email": user.email})

def verify_token(token: str, max_age_seconds=48*3600):
    try:
        data = serializer.loads(token, max_age=max_age_seconds)
        return data
    except SignatureExpired:
        return None  # expired
    except BadSignature:
        return None

def send_verification_email(user: User):
    token = generate_verify_token(user)
    link = url_for("verify_email", token=token, _external=True)
    user.verification_sent_at = datetime.utcnow()
    db.session.commit()

    subject = "تفعيل حسابك"
    if mail:
        try:
            msg = Message(subject=subject, recipients=[user.email])
            msg.body = render_template("email/verify_email.txt", link=link, user=user)
            msg.html = render_template("email/verify_email.html", link=link, user=user)
            mail.send(msg)
            logging.info("Verification email sent to %s", user.email)
        except Exception as e:
            logging.warning("Mail send failed, falling back to console: %s", e)
            print(f"[VERIFY LINK] {link}")
    else:
        # Console fallback for local dev
        print(f"[VERIFY LINK] {link}")

# ---------- Conversion & Area ----------
def _magick_cmd():
    for exe in ("magick", "convert"):
        try:
            subprocess.run([exe, "-version"], check=True, capture_output=True)
            return exe
        except Exception:
            continue
    return None

def _to_jpg_with_density(src_path: str, out_path: str, dpi: int, black_on_white: bool = True):
    exe = _magick_cmd()
    if not exe:
        raise FileNotFoundError("لم يتم العثور على ImageMagick (magick/convert). أضِفه إلى PATH.")
    bg_color = "white" if black_on_white else "black"
    cmd = [
      exe,
      "-density", str(dpi),
      "-units", "PixelsPerInch",
      src_path,
      "-background", bg_color,
      "-alpha", "remove",
      "-alpha", "off",
      "-flatten",
      "-colorspace", "sRGB",
      "-quality", "92",
      out_path,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)

def _count_black_pixels(img: Image.Image, threshold: int = THRESHOLD, black_on_white: bool = True):
    arr = np.array(img.convert("RGB"))
    lum = (0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]).astype(np.float32)
    # black_on_white=True → black = low luminance; False → invert criterion
    mask = (lum <= threshold) if black_on_white else (lum >= (255 - threshold))
    black_pixels = int(np.count_nonzero(mask))
    total_pixels = int(lum.size)
    return black_pixels, total_pixels

# ---------- Routes: UI ----------
@app.route("/")
def index():
    # If not authenticated, go sign in
    if not current_user.is_authenticated:
        return redirect(url_for("login"))
    # If authenticated but not verified, go verify
    if not current_user.is_verified:
        return redirect(url_for("verify_notice"))
    # Otherwise show the main tool page
    return render_template("index.html")

@app.route("/profile")
@login_required
def profile():
    return render_template("profile.html")

# ---------- Email verification routes ----------
@app.route("/verify/<token>")
def verify_email(token):
    data = verify_token(token)
    if not data:
        flash("رابط التفعيل غير صالح أو منتهي الصلاحية. أعد الإرسال.", "warn")
        return redirect(url_for("verify_notice"))
    user = User.query.get(int(data.get("uid", 0)))
    if not user or user.email != data.get("email"):
        flash("رابط التفعيل غير صالح.", "warn")
        return redirect(url_for("verify_notice"))
    if not user.is_verified:
        user.is_verified = True
        user.verified_at = datetime.utcnow()
        db.session.commit()
    flash("تم تفعيل بريدك الإلكتروني بنجاح.", "ok")
    return redirect(url_for("index"))

@app.route("/verify")
@login_required
def verify_notice():
    if current_user.is_verified:
        return redirect(url_for("index"))
    return render_template("verify_notice.html")

@app.post("/resend-verification")
@login_required
def resend_verification():
    if current_user.is_verified:
        return redirect(url_for("index"))
    send_verification_email(current_user)
    flash("تم إرسال رابط التفعيل إلى بريدك.", "ok")
    return redirect(url_for("verify_notice"))

# ---------- API: Calculate Area (uses whiteness_level 1..128) ----------
@app.route("/calculate_area", methods=["POST"])
@login_required
def calculate_area():
    # لا تسمح باستخدام الحاسبة قبل تفعيل البريد
    if not current_user.is_verified:
        return jsonify({"error": "يجب تفعيل البريد الإلكتروني قبل استخدام الحاسبة."}), 403

    # --- Input validation: file ---
    if "file" not in request.files:
        return jsonify({"error": "لم يتم رفع أي ملف"}), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "لم يتم اختيار ملف"}), 400

    fname_lower = file.filename.lower()
    ext = os.path.splitext(fname_lower)[1]
    if ext not in ALLOWED:
        return jsonify({"error": "الرجاء رفع ملف بصيغة AI أو EPS فقط"}), 400

    # --- Parameters from the UI ---
    # 'whiteness_level' 1..128 (maps to threshold); fallback to internal THRESHOLD if not given
    lvl_str = request.form.get("whiteness_level")
    try:
        threshold = int(lvl_str) if lvl_str is not None else THRESHOLD
        threshold = max(1, min(128, threshold))
    except ValueError:
        threshold = THRESHOLD
        threshold = max(1, min(128, threshold))

    # design contrast
    black_on_white = request.form.get("black_on_white", "1") in ("1", "true", "True")

    # which area to count: black (ink) or white (background)
    count_mode = (request.form.get("count_mode") or "black").strip().lower()
    if count_mode not in ("black", "white"):
        count_mode = "black"

    # --- Save & convert ---
    uid = uuid.uuid4().hex
    filename = secure_filename(file.filename)
    src_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{uid}_{filename}")
    file.save(src_path)

    out_path = os.path.join(app.config["CONVERTED_IMAGES_FOLDER"], f"{uid}.jpg")

    try:
        # Convert AI/EPS to JPG @ 254 DPI
        _to_jpg_with_density(src_path, out_path, DPI, black_on_white=black_on_white)

        # Count pixels
        img = Image.open(out_path).convert("RGB")
        black_pixels, total_pixels = _count_black_pixels(
            img,
            threshold=threshold,
            black_on_white=black_on_white
        )
        white_pixels = total_pixels - black_pixels

        # percentages
        blackness_percent  = (black_pixels / total_pixels * 100.0) if total_pixels else 0.0
        whiteness_percent  = (white_pixels / total_pixels * 100.0) if total_pixels else 0.0

        # physical area (cm²/mm²) based on selected target
        # NOTE: we still compute it, but you don't have to display it in the UI
        target_pixels = black_pixels if count_mode == "black" else white_pixels
        area_cm2 = target_pixels / PIXELS_PER_CM_SQUARED
        area_mm2 = area_cm2 * 100.0

        # preview
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92)
        img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        return jsonify({
            "area_mode": count_mode,               # "black" or "white"
            "area_cm2_physical": area_cm2,         # still returned (UI can ignore)
            "area_mm2_physical": area_mm2,         # still returned (UI can ignore)

            "black_pixels": black_pixels,
            "white_pixels": white_pixels,
            "total_pixels": total_pixels,
            "blackness_percent": blackness_percent,
            "whiteness_percent": whiteness_percent,

            "dpi_used": DPI,
            "px_per_cm2": PIXELS_PER_CM_SQUARED,
            "threshold_used": threshold,           # actual threshold used
            "whiteness_level": threshold,          # exposed as requested (1..128)
            "black_on_white": int(black_on_white),

            "image_base64": img_b64
        })

    except subprocess.CalledProcessError as e:
        return jsonify({"error": f"فشل التحويل بـ ImageMagick: {e.stderr or e}"}), 500
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 500
    except Exception as e:
        return jsonify({"error": f"حدث خطأ غير متوقع: {str(e)}"}), 500
    finally:
        # cleanup
        for p in (src_path, out_path):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

# ---------- Auth ----------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        if not email or not password:
            flash("يرجى إدخال البريد وكلمة المرور.", "warn")
            return redirect(url_for("register"))
        if User.query.filter_by(email=email).first():
            flash("الحساب موجود بالفعل.", "warn")
            return redirect(url_for("register"))
        u = User(email=email)
        u.set_password(password)
        db.session.add(u); db.session.commit()
        send_verification_email(u)
        login_user(u)  # logged in but not allowed to use calculator until verified
        return redirect(url_for("verify_notice"))
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        u = User.query.filter_by(email=email).first()
        if not u or not u.check_password(password):
            flash("بيانات دخول غير صحيحة.", "warn")
            return redirect(url_for("login"))
        login_user(u)
        if not u.is_verified:
            return redirect(url_for("verify_notice"))
        return redirect(url_for("index"))
    return render_template("login.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("index"))

# ---------- Admin (optional; requires templates/admin.html) ----------
@app.route("/admin")
@login_required
@admin_required
def admin_dashboard():
    users = User.query.order_by(User.id.desc()).all()
    return render_template("admin.html", users=users)

@app.post("/admin/toggle-sub/<int:user_id>")
@login_required
@admin_required
def admin_toggle_subscription(user_id):
    u = User.query.get_or_404(user_id)
    u.subscription_status = "active" if u.subscription_status != "active" else "free"
    db.session.commit()
    flash("تم تحديث حالة الاشتراك للمستخدم.", "ok")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/toggle-admin/<int:user_id>")
@login_required
@admin_required
def admin_toggle_admin(user_id):
    u = User.query.get_or_404(user_id)
    if u.id == current_user.id:
        flash("لا يمكنك إزالة صلاحية الأدمن عن نفسك.", "warn")
        return redirect(url_for("admin_dashboard"))
    u.is_admin = not u.is_admin
    db.session.commit()
    flash("تم تحديث صلاحيات المستخدم.", "ok")
    return redirect(url_for("admin_dashboard"))

@app.post("/admin/delete/<int:user_id>")
@login_required
@admin_required
def admin_delete_user(user_id):
    u = User.query.get_or_404(user_id)
    if u.id == current_user.id:
        flash("لا يمكنك حذف حسابك الأدمن من هنا.", "warn")
        return redirect(url_for("admin_dashboard"))
    db.session.delete(u); db.session.commit()
    flash("تم حذف المستخدم.", "ok")
    return redirect(url_for("admin_dashboard"))

# ---------- CLI: seed admin from env ----------
@app.cli.command("seed-admin")
def seed_admin():
    """Create/update admin using ADMIN_EMAIL and ADMIN_PASSWORD env vars."""
    with app.app_context():
        ensure_admin_from_env()
    click.echo("Admin user ensured/updated.")

# ---------- Main ----------
if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "5000"))
    app.run(host=host, port=port, debug=True)
