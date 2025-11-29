from flask import Flask, render_template, request, jsonify, redirect, send_file
import time
from datetime import datetime
import json
import os
import pandas as pd
import io

app = Flask(__name__)

# ---------------- Config / Data file -------------------
DATA_FILE = "data.json"

# ---------------- Default structures -------------------
def default_production_data():
    return {
        "current_item": "",
        "time_in_sec": 0,
        "count": 0,
        "start_time": None,
        "running": False,
        "target_count": 0,
        "items_queue": []  # queue: items processed from index 0
    }

# Load or initialize data safely
if os.path.exists(DATA_FILE) and os.path.getsize(DATA_FILE) > 0:
    try:
        with open(DATA_FILE, "r") as f:
            data = json.load(f)
            production_data = data.get("production_data", default_production_data())
            report_history = data.get("report_history", [])
    except (json.JSONDecodeError, ValueError):
        # corrupted or empty file -> start fresh (but keep file)
        production_data = default_production_data()
        report_history = []
else:
    production_data = default_production_data()
    report_history = []

# ---------------- Shift timings (decimal hours) -------------------
# A: 12:30AM-7:30AM, B:7:20AM-4:00PM, C:4:00PM-12:30AM
shifts = {
    "A": (0.5, 7.5),     # 00:30 - 07:30
    "B": (7.3333333, 16),# 07:20 - 16:00
    "C": (16, 24.5)      # 16:00 - 00:30 (overnight handled in logic)
}

# ---------------- Helpers -------------------
def save_data():
    """Write production_data and reports to JSON file."""
    try:
        with open(DATA_FILE, "w") as f:
            json.dump({
                "production_data": production_data,
                "report_history": report_history
            }, f, indent=4, default=str)
    except Exception as e:
        print("Failed saving data.json:", e)

def compute_shift_for_datetime(dt: datetime):
    """Return shift name for a datetime object."""
    h = dt.hour + dt.minute / 60.0
    for s, (start, end) in shifts.items():
        if start < end:
            if start <= h < end:
                return s
        else:
            # overnight range (start > end)
            if h >= start or h < end:
                return s
    return "C"

def get_current_shift():
    return compute_shift_for_datetime(datetime.now())

def item_matches_current_shift(item, cur_shift):
    """Check item.shift equals current shift (string)."""
    return str(item.get("shift", "")).upper() == str(cur_shift).upper()

# ---------------- ROUTES -------------------

# Dashboard: compute shift totals and render
@app.route("/")
def dashboard():
    # compute shift totals from report_history
    shift_totals = {"A": {"count": 0, "time": 0}, "B": {"count": 0, "time": 0}, "C": {"count": 0, "time": 0}}
    for r in report_history:
        sh = r.get("shift", "C")
        if sh not in shift_totals:
            shift_totals[sh] = {"count": 0, "time": 0}
        shift_totals[sh]["count"] += int(r.get("count", 0))
        shift_totals[sh]["time"] += int(r.get("total_seconds", 0))

    current_shift = get_current_shift()

    # filter queue for the current shift (for display in settings/dashboard preview)
    filtered_queue = [it for it in production_data.get("items_queue", []) if item_matches_current_shift(it, current_shift)]

    # send filtered_queue optionally to template (if you want to show queue on dashboard)
    return render_template("dashboard.html",
                           data=production_data,
                           shift_totals=shift_totals,
                           current_shift=current_shift,
                           filtered_queue=filtered_queue)

# Settings page
@app.route("/settings")
def settings():
    # show full queue in settings (all shifts) so operator can manage entries
    return render_template("settings.html", production_data=production_data)

# Add new item (append to queue)
@app.route("/save_settings", methods=["POST"])
def save_settings():
    item_name = request.form.get("item", "").strip()
    try:
        seconds = int(request.form.get("seconds", 0))
    except:
        seconds = 0
    try:
        total_count = int(request.form.get("total_count", 0))
    except:
        total_count = 0
    shift = request.form.get("shift", "A").upper()

    if shift not in shifts:
        shift = "A"

    if not item_name:
        # minimal validation: require item name
        return redirect("/settings")

    # If queue was empty before adding, remember that state
    queue_was_empty = len(production_data.get("items_queue", [])) == 0

    production_data["items_queue"].append({
        "item": item_name,
        "seconds": seconds,
        "target_count": total_count,
        "shift": shift,
        "added_time": datetime.now().isoformat()
    })

    # If queue was empty and production_data had no current_item,
    # set current_item ONLY if the newly added item's shift matches the current shift.
    if queue_was_empty and (not production_data.get("current_item")):
        cur_shift = get_current_shift()
        if shift == cur_shift:
            head = production_data["items_queue"][0]
            production_data["current_item"] = head["item"]
            production_data["time_in_sec"] = head["seconds"]
            production_data["target_count"] = head["target_count"]
            production_data["count"] = 0
            production_data["start_time"] = None
            production_data["running"] = False
        else:
            # Do NOT set current_item because the item belongs to a different shift.
            # Leave production_data.current_item untouched (or empty) so dashboard won't show it.
            production_data["current_item"] = production_data.get("current_item", "")
            production_data["time_in_sec"] = production_data.get("time_in_sec", 0)
            production_data["target_count"] = production_data.get("target_count", 0)
            production_data["count"] = production_data.get("count", 0)

    save_data()
    return redirect("/settings")

# Start production: always start producing the queue head (index 0)
@app.route("/start", methods=["POST"])
def start():
    # ensure there's something to run
    if production_data["items_queue"]:
        # make sure production_data fields match queue head
        head = production_data["items_queue"][0]
        production_data["current_item"] = head["item"]
        production_data["time_in_sec"] = head["seconds"]
        production_data["target_count"] = head["target_count"]
        production_data["count"] = 0
        production_data["start_time"] = time.time()
        production_data["running"] = True
        save_data()
        return jsonify({"status": "started"})
    else:
        return jsonify({"status": "no-items"}), 400

# Stop production (pause).
@app.route("/stop", methods=["POST"])
def stop():
    production_data["running"] = False
    save_data()
    return jsonify({"status": "stopped"})

# Update: returns live values for dashboard
@app.route("/update")
def update():
    elapsed_seconds = 0

    # If running and head item defined
    if production_data["running"] and production_data.get("time_in_sec", 0) > 0 and production_data.get("start_time"):
        elapsed_seconds = int(time.time() - float(production_data["start_time"]))
        # how many completed units for current head item
        count = elapsed_seconds // int(production_data["time_in_sec"])

        # If we reached or exceeded target_count -> finalize this item
        if count >= int(production_data["target_count"]):
            # Record session
            start_time_dt = datetime.fromtimestamp(float(production_data["start_time"]))
            stop_time_dt = datetime.now()
            shift_name = compute_shift_for_datetime(start_time_dt)

            report_history.append({
                "item": production_data["current_item"],
                "seconds_per_item": production_data["time_in_sec"],
                "count": int(production_data["target_count"]),
                "start_time": start_time_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "stop_time": stop_time_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "total_seconds": int(production_data["target_count"]) * int(production_data["time_in_sec"]),
                "shift": shift_name
            })

            # remove head from queue
            if production_data["items_queue"]:
                production_data["items_queue"].pop(0)

            # if there's a next item, set it as current and keep running
            if production_data["items_queue"]:
                nxt = production_data["items_queue"][0]
                production_data["current_item"] = nxt["item"]
                production_data["time_in_sec"] = nxt["seconds"]
                production_data["target_count"] = nxt["target_count"]
                production_data["count"] = 0
                production_data["start_time"] = time.time()
            else:
                # no more items
                production_data["current_item"] = ""
                production_data["time_in_sec"] = 0
                production_data["target_count"] = 0
                production_data["count"] = 0
                production_data["start_time"] = None
                production_data["running"] = False

            save_data()
            elapsed_seconds = 0
        else:
            production_data["count"] = int(count)
    else:
        # not running: no elapsed
        elapsed_seconds = 0

    # prepare what dashboard should display:
    cur_shift = get_current_shift()

    if production_data["running"]:
        # show actual running head
        display_item = production_data["current_item"]
        display_time_sec = production_data["time_in_sec"]
        display_target = production_data["target_count"]
    else:
        # when not running: show preview only for items that match current shift
        # find last item in queue for current shift (if any)
        display_item = ""
        display_time_sec = 0
        display_target = 0
        for it in reversed(production_data.get("items_queue", [])):
            if item_matches_current_shift(it, cur_shift):
                display_item = it.get("item", "")
                display_time_sec = it.get("seconds", 0)
                display_target = it.get("target_count", 0)
                break

    return jsonify({
        "current_item": display_item,
        "time_in_sec": display_time_sec,
        "count": production_data.get("count", 0),
        "target_count": display_target,
        "elapsed_seconds": elapsed_seconds,
        "running": production_data.get("running", False),
        "current_shift": cur_shift
    })

# Report page with filtering
@app.route("/report", methods=["GET"])
def report():
    filtered_reports = report_history.copy()

    from_date = request.args.get("from_date")
    to_date = request.args.get("to_date")
    report_type = request.args.get("report_type")
    month_filter = request.args.get("month")
    shift_filter = request.args.get("shift")

    # Only apply filters if at least one param present
    if from_date or to_date or report_type or month_filter or shift_filter:
        if from_date and to_date:
            filtered_reports = [r for r in filtered_reports if from_date <= r["start_time"][:10] <= to_date]
        if report_type == "month" and month_filter:
            filtered_reports = [r for r in filtered_reports if r["start_time"][:7] == month_filter]
        if report_type == "shift" and shift_filter:
            filtered_reports = [r for r in filtered_reports if r.get("shift") == shift_filter]

    return render_template("report.html", reports=filtered_reports, report_type=report_type)

# Edit item
@app.route("/edit_item/<int:idx>", methods=["GET", "POST"])
def edit_item(idx):
    if idx < 0 or idx >= len(production_data["items_queue"]):
        return redirect("/settings")
    item = production_data["items_queue"][idx]
    if request.method == "POST":
        item_name = request.form.get("item", item["item"]).strip()
        try:
            seconds = int(request.form.get("seconds", item["seconds"]))
        except:
            seconds = item["seconds"]
        try:
            target_count = int(request.form.get("total_count", item["target_count"]))
        except:
            target_count = item["target_count"]
        shift = request.form.get("shift", item.get("shift", "A")).upper()
        if shift not in shifts:
            shift = item.get("shift", "A")

        production_data["items_queue"][idx] = {
            "item": item_name,
            "seconds": seconds,
            "target_count": target_count,
            "shift": shift,
            "added_time": item.get("added_time", datetime.now().isoformat())
        }
        # if editing head and not production running, update current_item fields too
        if idx == 0 and not production_data["running"]:
            head = production_data["items_queue"][0]
            production_data["current_item"] = head["item"]
            production_data["time_in_sec"] = head["seconds"]
            production_data["target_count"] = head["target_count"]
            production_data["count"] = 0
        save_data()
        return redirect("/settings")
    return render_template("edit_item.html", idx=idx, item=item)

# Delete item
@app.route("/delete_item/<int:idx>", methods=["POST"])
def delete_item(idx):
    if 0 <= idx < len(production_data["items_queue"]):
        was_head = (idx == 0)
        production_data["items_queue"].pop(idx)
        # adjust current fields if needed
        if was_head and not production_data["running"]:
            if production_data["items_queue"]:
                head = production_data["items_queue"][0]
                production_data["current_item"] = head["item"]
                production_data["time_in_sec"] = head["seconds"]
                production_data["target_count"] = head["target_count"]
                production_data["count"] = 0
                production_data["start_time"] = None
            else:
                production_data.update({
                    "current_item": "",
                    "time_in_sec": 0,
                    "target_count": 0,
                    "count": 0,
                    "start_time": None
                })
        if was_head and production_data["running"]:
            # stop production safely if head removed while running
            production_data["running"] = False
            production_data["start_time"] = None
        save_data()
    return redirect("/settings")

# Return preview of latest added item (for dashboard when not running)
@app.route("/get_latest_item")
def get_latest_item():
    cur_shift = get_current_shift()
    # find last added item that matches current shift
    for it in reversed(production_data.get("items_queue", [])):
        if item_matches_current_shift(it, cur_shift):
            return jsonify({
                "current_item": it.get("item", ""),
                "time_in_sec": it.get("seconds", 0),
                "target_count": it.get("target_count", 0),
                "count": 0,
                "running": production_data.get("running", False),
                "shift": cur_shift
            })
    return jsonify({
        "current_item": "",
        "time_in_sec": 0,
        "target_count": 0,
        "count": 0,
        "running": production_data.get("running", False),
        "shift": cur_shift
    })

# Current shift
@app.route("/current_shift")
def current_shift():
    now = datetime.now()
    shift = compute_shift_for_datetime(now)
    return jsonify({"shift": shift})

# Export to Excel (same filters as /report)
@app.route("/export_excel")
def export_excel():
    filtered_reports = report_history.copy()
    from_date = request.args.get("from_date")
    to_date = request.args.get("to_date")
    report_type = request.args.get("report_type")
    month_filter = request.args.get("month")
    shift_filter = request.args.get("shift")

    if from_date or to_date or report_type or month_filter or shift_filter:
        if from_date and to_date:
            filtered_reports = [r for r in filtered_reports if from_date <= r["start_time"][:10] <= to_date]
        if report_type == "month" and month_filter:
            filtered_reports = [r for r in filtered_reports if r["start_time"][:7] == month_filter]
        if report_type == "shift" and shift_filter:
            filtered_reports = [r for r in filtered_reports if r.get("shift") == shift_filter]

    if not filtered_reports:
        return "No data to export", 400

    df = pd.DataFrame(filtered_reports)
    cols = [c for c in ["item", "seconds_per_item", "count", "start_time", "stop_time", "total_seconds", "shift"] if c in df.columns]
    df = df[cols]

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Report")
    output.seek(0)

    return send_file(output,
                     download_name="production_report.xlsx",
                     as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

# ---------------- Run -------------------
if __name__ == "__main__":
    app.run(debug=True)
