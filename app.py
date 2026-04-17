"""
Auto Daily Report - Flask 웹 앱
"""

import os
import json
import base64
from datetime import datetime
from pathlib import Path

from flask import Flask, request, jsonify, render_template, send_file

import main as backend

app = Flask(__name__)
PORT = int(os.environ.get("PORT", 5000))


@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# 사용자 / 로그인
# ---------------------------------------------------------------------------
@app.route("/api/check-login", methods=["GET"])
def api_check_login():
    return jsonify(backend.check_login())


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.json or {}
    return jsonify(
        backend.login(data.get("team", ""), data.get("name", ""), data.get("rank", ""))
    )


@app.route("/api/logout", methods=["POST"])
def api_logout():
    return jsonify(backend.logout())


# ---------------------------------------------------------------------------
# 이메일 설정
# ---------------------------------------------------------------------------
@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    return jsonify(backend.read_email_config())


@app.route("/api/settings", methods=["POST"])
def api_save_settings():
    return jsonify(backend.save_settings(request.json or {}))


# ---------------------------------------------------------------------------
# 업무(Task) 관리 - 큰 업무 + 세부 업무
# ---------------------------------------------------------------------------
@app.route("/api/tasks", methods=["GET"])
def api_get_tasks():
    date = request.args.get("date")
    tasks = backend.read_tasks()
    if date:
        tasks = [t for t in tasks if t.get("date") == date]
    return jsonify(tasks)


@app.route("/api/tasks", methods=["POST"])
def api_save_tasks():
    tasks = request.json
    backend.write_tasks(tasks if isinstance(tasks, list) else [])
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# 주간 보고
# ---------------------------------------------------------------------------
@app.route("/api/weekly/status", methods=["GET"])
def api_weekly_status():
    return jsonify(backend.get_weekly_status())


@app.route("/api/weekly", methods=["GET"])
def api_get_weekly():
    week_key = request.args.get("weekKey")
    target = request.args.get("target")
    return jsonify(backend.get_weekly_data({"weekKey": week_key, "target": target}))


@app.route("/api/weekly", methods=["POST"])
def api_save_weekly():
    return jsonify(backend.save_weekly_data(request.json or {}))


@app.route("/api/weekly/finalize", methods=["POST"])
def api_finalize_weekly():
    return jsonify(backend.finalize_weekly_data(request.json or {}))


# ---------------------------------------------------------------------------
# 보고서 발송 (PDF 생성 + 이메일)
# ---------------------------------------------------------------------------
@app.route("/api/report/send", methods=["POST"])
def api_send_report():
    data = request.json or {}
    is_weekly = bool(data.get("isWeekly", False))
    skip_email = bool(data.get("skipEmail", False))
    report_rows = data.get("rows", [])  # 클라이언트에서 전달한 보고서 행 데이터

    if not is_weekly:
        backend.record_daily_send_request()

    user_name = backend.get_user_name()
    save_dir = backend.get_save_path(is_weekly)
    file_name = backend.get_pdf_filename(is_weekly, user_name)
    pdf_path = save_dir / file_name

    # 사용자 정보 읽기
    user_info = {}
    user_path = backend.get_user_data_path()
    if user_path.exists():
        try:
            user_info = json.loads(user_path.read_text("utf-8"))
        except Exception:
            pass

    # PDF 생성
    today = backend.get_local_date_string()
    pdf_ok = backend.generate_daily_pdf(report_rows, user_info, today, pdf_path)

    if not pdf_ok:
        return jsonify({"success": False, "message": "PDF 생성에 실패했습니다."})

    if skip_email:
        return jsonify(
            {
                "success": True,
                "emailSent": False,
                "message": "PDF가 저장되었습니다.",
                "filePath": str(pdf_path),
                "fileName": file_name,
            }
        )

    result = backend.send_email_with_attachment(pdf_path, is_weekly=is_weekly)
    result["filePath"] = str(pdf_path)
    result["fileName"] = file_name
    return jsonify(result)


@app.route("/api/report/download", methods=["POST"])
def api_download_report():
    """PDF 생성 후 다운로드"""
    data = request.json or {}
    report_rows = data.get("rows", [])
    is_weekly = bool(data.get("isWeekly", False))

    user_name = backend.get_user_name()
    save_dir = backend.get_save_path(is_weekly)
    file_name = backend.get_pdf_filename(is_weekly, user_name)
    pdf_path = save_dir / file_name

    user_info = {}
    user_path = backend.get_user_data_path()
    if user_path.exists():
        try:
            user_info = json.loads(user_path.read_text("utf-8"))
        except Exception:
            pass

    today = backend.get_local_date_string()
    pdf_ok = backend.generate_daily_pdf(report_rows, user_info, today, pdf_path)

    if not pdf_ok:
        return jsonify({"success": False, "message": "PDF 생성 실패"}), 500

    return send_file(
        str(pdf_path),
        as_attachment=True,
        download_name=file_name,
        mimetype="application/pdf",
    )


# ---------------------------------------------------------------------------
# 특이사항
# ---------------------------------------------------------------------------
@app.route("/api/special-note", methods=["GET"])
def api_get_special_note():
    return jsonify({"content": backend.get_special_note()})


@app.route("/api/special-note", methods=["POST"])
def api_save_special_note():
    backend.save_special_note((request.json or {}).get("content", ""))
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    backend.initialize_app()

    def _auto_send_callback(is_weekly=False):
        try:
            user_name = backend.get_user_name()
            save_dir = backend.get_save_path(is_weekly)
            file_name = backend.get_pdf_filename(is_weekly, user_name)
            pdf_path = save_dir / file_name
            user_info = {}
            user_path = backend.get_user_data_path()
            if user_path.exists():
                try:
                    user_info = json.loads(user_path.read_text("utf-8"))
                except Exception:
                    pass
            rows = []
            for i, t in enumerate(backend.get_today_tasks()):
                rows.append(
                    {
                        "num": i + 1,
                        "name": t.get("name", ""),
                        "subTasks": t.get("subTasks", []),
                    }
                )
            today = backend.get_local_date_string()
            backend.generate_daily_pdf(rows, user_info, today, pdf_path)
            backend.send_email_with_attachment(
                pdf_path, is_weekly=is_weekly, is_auto=True
            )
        except Exception as e:
            print(f"자동 발송 실패: {e}")

    backend.set_auto_send_callback(_auto_send_callback)
    app.run(host="0.0.0.0", port=PORT, debug=False)
