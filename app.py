"""AquaSense - Smart Community Water Consumption Intelligence"""
import os, random, secrets
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import selectinload

app = Flask(__name__)
db_url = os.environ.get("DATABASE_URL", "sqlite:///aquasense.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(16)
db = SQLAlchemy(app)

IST = timezone(timedelta(hours=5, minutes=30))
def today():
    return datetime.now(IST).date()

# ---------- Database tables ----------
class Household(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    area = db.Column(db.String(100), nullable=False)
    members = db.Column(db.Integer, nullable=False)
    daily_limit = db.Column(db.Float, nullable=False)
    records = db.relationship("Record", backref="household", cascade="all, delete-orphan",
                              order_by="Record.day")
    @property
    def code(self):
        return f"AQ-{self.id:04d}"

class Record(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    household_id = db.Column(db.Integer, db.ForeignKey("household.id"), nullable=False)
    day = db.Column(db.Date, nullable=False)
    litres = db.Column(db.Float, nullable=False)
    __table_args__ = (db.UniqueConstraint("household_id", "day"),)
    @property
    def extra(self):
        return max(0, self.litres - self.household.daily_limit)

class Setting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    rate = db.Column(db.Float, default=0.10)         # rupees per extra litre
    high_fine = db.Column(db.Float, default=100.0)   # monthly fine that raises an alert

class Activity(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    text = db.Column(db.String(250), nullable=False)
    at = db.Column(db.DateTime, default=lambda: datetime.now(IST).replace(tzinfo=None))

def settings():
    s = db.session.get(Setting, 1)
    if not s:
        s = Setting(id=1)
        db.session.add(s)
        db.session.commit()
    return s

def log(text):
    db.session.add(Activity(text=text[:250]))

# ---------- Security ----------
@app.before_request
def protect():
    # Set APP_PASSWORD when the site is online, so strangers cannot edit data.
    password = os.environ.get("APP_PASSWORD")
    if password:
        auth = request.authorization
        if not auth or not secrets.compare_digest((auth.password or "").encode(), password.encode()):
            return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="AquaSense"'})
    if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
        abort(400, "Form expired. Go back, refresh the page and try again.")

@app.context_processor
def inject():
    session.setdefault("csrf", secrets.token_hex(16))
    return {"csrf": session["csrf"]}

# ---------- Calculations ----------
def households():
    return Household.query.options(selectinload(Household.records)).order_by(Household.id).all()

def usage_status(percent):
    if percent is None: return ("No data", "grey")
    if percent > 100: return ("Over limit", "red")
    if percent >= 80: return ("High", "yellow")
    return ("Normal", "green")

def meter(h):
    last = h.records[-1] if h.records else None
    percent = round(last.litres / h.daily_limit * 100) if last else None
    label, colour = usage_status(percent)
    return {"h": h, "last": last, "percent": percent, "label": label, "colour": colour}

def leak_check(h):
    """Rule: compare the latest reading with the average of up to 14 earlier readings."""
    if len(h.records) < 6:
        return None
    latest = h.records[-1]
    previous = h.records[-15:-1]
    average = sum(r.litres for r in previous) / len(previous)
    if average <= 0:
        return None
    increase = (latest.litres - average) / average * 100
    if increase >= 50: label, colour = "Possible leakage", "red"
    elif increase >= 25: label, colour = "Unusually high", "yellow"
    else: label, colour = "Normal", "green"
    return {"h": h, "average": average, "latest": latest, "increase": increase,
            "label": label, "colour": colour}

def month_records(h):
    t = today()
    return [r for r in h.records if (r.day.year, r.day.month) == (t.year, t.month)]

def build_alerts(hs):
    s, alerts = settings(), []
    def add(level, title, h, detail):
        alerts.append({"level": level, "title": title, "h": h, "detail": detail})
    for h in hs:
        if not h.records:
            continue
        last = h.records[-1]
        if last.extra > 0:
            add("red", "Daily limit exceeded", h,
                f"{last.litres:.0f} L used on {last.day:%d %b}, limit {h.daily_limit:.0f} L")
        leak = leak_check(h)
        if leak and leak["colour"] != "green":
            title = "Possible leakage pattern" if leak["colour"] == "red" else "Unusually high consumption"
            add(leak["colour"], title, h, f"{leak['increase']:.0f}% above recent average")
        month = month_records(h)
        used = sum(r.litres for r in month)
        if month and used > h.daily_limit * len(month):
            add("yellow", "Excessive monthly consumption", h,
                f"{used:.0f} L over {len(month)} recorded days this month")
        fine = sum(r.extra for r in month) * s.rate
        if fine >= s.high_fine:
            add("red", "High estimated fine", h, f"₹{fine:.2f} this month")
    return sorted(alerts, key=lambda a: a["level"] != "red")

def totals(records, key):
    result = defaultdict(float)
    for r in records:
        result[key(r)] += r.litres
    return dict(sorted(result.items()))

# ---------- Pages ----------
@app.route("/")
def dashboard():
    hs = households()
    records = [r for h in hs for r in h.records]
    month = [r for h in hs for r in month_records(h)]
    daily = totals(records, lambda r: r.day)
    weekly = totals(records, lambda r: r.day - timedelta(days=r.day.weekday()))
    monthly = totals(records, lambda r: r.day.strftime("%Y-%m"))
    latest_day = max(daily) if daily else None
    allowed = sum(r.household.daily_limit for r in month)
    month_total = sum(r.litres for r in month)
    extra = sum(r.extra for r in month)
    saved = sum(max(0, r.household.daily_limit - r.litres) for r in month)
    alerts = build_alerts(hs)
    stats = {
        "total": sum(r.litres for r in records), "households": len(hs),
        "daily": daily.get(latest_day, 0), "latest_day": latest_day,
        "monthly": month_total, "extra": extra, "fine": extra * settings().rate,
        "alerts": len(alerts),
        "leaks": sum(1 for h in hs if (c := leak_check(h)) and c["colour"] == "red"),
        "saved": saved,
        "used_percent": round(month_total / allowed * 100) if allowed else 0,
        "within_percent": round(sum(1 for r in month if r.extra == 0) / len(month) * 100) if month else 0,
    }
    def series(d, n):
        items = list(d.items())[-n:]
        return {"x": [str(k) for k, _ in items], "y": [v for _, v in items]}
    areas = defaultdict(float)
    for r in month:
        areas[r.household.area] += r.litres
    charts = {
        "daily": series(daily, 30), "weekly": series(weekly, 8), "monthly": series(monthly, 6),
        "compare": {"x": [h.name for h in hs], "y": [sum(r.litres for r in month_records(h)) for h in hs]},
        "areas": {"labels": list(areas), "values": list(areas.values())},
        "used": stats["used_percent"], "within": stats["within_percent"],
    }
    activity = Activity.query.order_by(Activity.id.desc()).limit(7).all()
    return render_template("dashboard.html", s=stats, charts=charts, alerts=alerts[:6], activity=activity)

def household_form():
    name, area = request.form["name"].strip(), request.form["area"].strip()
    members, limit = int(request.form["members"]), float(request.form["daily_limit"])
    if not name or not area or members < 1 or not 0 < limit < 1_000_000:
        raise ValueError
    return {"name": name[:100], "area": area[:100], "members": members, "daily_limit": limit}

@app.route("/households", methods=["GET", "POST"])
@app.route("/households/<int:hid>/edit", methods=["GET", "POST"])
def household_page(hid=None):
    editing = db.get_or_404(Household, hid) if hid else None
    if request.method == "POST":
        try:
            data = household_form()
        except (ValueError, KeyError):
            flash("Please enter valid household details.")
            return redirect(request.path)
        if editing:
            for key, value in data.items():
                setattr(editing, key, value)
        else:
            db.session.add(Household(**data))
        log(f"{'Updated' if editing else 'Added'} household {data['name']}")
        db.session.commit()
        flash("Household saved.")
        return redirect(url_for("household_page"))
    q, area = request.args.get("q", "").strip().lower(), request.args.get("area", "")
    hs = households()
    shown = [h for h in hs if (not area or h.area == area)
             and (q in h.name.lower() or q in h.code.lower() or q in h.area.lower())]
    return render_template("households.html", households=shown, editing=editing,
                           areas=sorted({h.area for h in hs}), q=q, area=area)

@app.post("/households/<int:hid>/delete")
def household_delete(hid):
    h = db.get_or_404(Household, hid)
    log(f"Deleted household {h.name}")
    db.session.delete(h)
    db.session.commit()
    flash("Household deleted.")
    return redirect(url_for("household_page"))

@app.route("/households/<int:hid>")
def household_history(hid):
    h = db.get_or_404(Household, hid)
    chart = {"x": [str(r.day) for r in h.records], "y": [r.litres for r in h.records], "limit": h.daily_limit}
    return render_template("history.html", h=h, chart=chart)

def parse_day(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None

@app.route("/consumption", methods=["GET", "POST"])
@app.route("/consumption/<int:rid>/edit", methods=["GET", "POST"])
def consumption(rid=None):
    editing = db.get_or_404(Record, rid) if rid else None
    if request.method == "POST":
        h = db.session.get(Household, request.form.get("household_id", type=int) or 0)
        day = parse_day(request.form.get("day"))
        litres = request.form.get("litres", type=float)
        if not h or not day or day > today() or litres is None or not 0 <= litres < 1_000_000:
            flash("Enter a household, a date that is not in the future, and valid litres.")
            return redirect(request.path)
        same = Record.query.filter_by(household_id=h.id, day=day).first()
        if same and same != editing:
            flash("A record already exists for this household and date. Edit that record instead.")
            return redirect(request.path)
        record = editing or Record()
        record.household, record.day, record.litres = h, day, litres
        db.session.add(record)
        log(f"{'Edited' if editing else 'Recorded'} {litres:.0f} L for {h.name} on {day:%d %b}")
        db.session.commit()
        flash("Record saved.")
        return redirect(url_for("consumption"))
    hid = request.args.get("household", type=int)
    start, end = parse_day(request.args.get("start")), parse_day(request.args.get("end"))
    query = Record.query
    if hid: query = query.filter(Record.household_id == hid)
    if start: query = query.filter(Record.day >= start)
    if end: query = query.filter(Record.day <= end)
    records = query.order_by(Record.day.desc(), Record.id.desc()).all()
    t = today()
    base = [r for r in Record.query.all() if not hid or r.household_id == hid]
    summary = {
        "Today": sum(r.litres for r in base if r.day == t),
        "Last 7 days": sum(r.litres for r in base if t - timedelta(days=6) <= r.day <= t),
        "This month": sum(r.litres for r in base if (r.day.year, r.day.month) == (t.year, t.month)),
        "Filtered total": sum(r.litres for r in records),
    }
    return render_template("consumption.html", records=records, households=households(), editing=editing,
                           summary=summary, hid=hid, start=start, end=end, today=t)

@app.post("/consumption/<int:rid>/delete")
def record_delete(rid):
    r = db.get_or_404(Record, rid)
    log(f"Deleted record of {r.household.name} on {r.day:%d %b}")
    db.session.delete(r)
    db.session.commit()
    flash("Record deleted.")
    return redirect(url_for("consumption"))

@app.route("/monitoring")
def monitoring():
    meters = [meter(h) for h in households()]
    gauges = [{"id": m["h"].id, "value": m["percent"] or 0, "colour": m["colour"]} for m in meters]
    return render_template("monitoring.html", meters=meters, gauges=gauges)

@app.route("/leakage")
def leakage():
    checks = [c for h in households() if (c := leak_check(h))]
    return render_template("leakage.html", checks=sorted(checks, key=lambda c: -c["increase"]))

@app.route("/alerts")
def alerts_page():
    hs = households()
    alerts = build_alerts(hs)
    flagged = {a["h"].id for a in alerts}
    normal = [h for h in hs if h.records and h.id not in flagged]
    return render_template("alerts.html", alerts=alerts, normal=normal)

@app.route("/fines", methods=["GET", "POST"])
def fines():
    s = settings()
    if request.method == "POST":
        rate = request.form.get("rate", type=float)
        high = request.form.get("high_fine", type=float)
        if rate is None or high is None or not 0 <= rate < 10000 or not 0 < high < 10_000_000:
            flash("Enter valid values.")
        else:
            s.rate, s.high_fine = rate, high
            log(f"Fine rate set to ₹{rate:.2f} per litre")
            db.session.commit()
            flash("Fine settings saved.")
        return redirect(url_for("fines"))
    rows = []
    for h in households():
        extra = sum(r.extra for r in month_records(h))
        rows.append({"h": h, "extra": extra, "fine": extra * s.rate})
    return render_template("fines.html", rows=rows, s=s, total=sum(r["fine"] for r in rows))

# ---------- Demo data: run "flask --app app seed" ----------
@app.cli.command("seed")
def seed():
    if Household.query.first():
        print("Database already has data. Nothing added.")
        return
    random.seed(7)
    demo = [("Demo House A", "North Block", 4, 540), ("Demo House B", "North Block", 3, 405),
            ("Demo House C", "Lake View", 5, 675), ("Demo House D", "Lake View", 2, 270),
            ("Demo House E", "Green Park", 6, 810)]
    for i, (name, area, members, limit) in enumerate(demo):
        h = Household(name=name, area=area, members=members, daily_limit=limit)
        for ago in range(59, -1, -1):
            litres = limit * random.uniform(0.65, 1.02)
            if i == 2 and ago == 0: litres = limit * 1.7   # sample spike
            h.records.append(Record(day=today() - timedelta(days=ago), litres=round(litres)))
        db.session.add(h)
    log("Loaded demo data")
    db.session.commit()
    print("Demo data added.")

with app.app_context():
    db.create_all()

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
