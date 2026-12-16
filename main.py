import os, secrets, hashlib, hmac, smtplib
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from fastapi import FastAPI
from fastapi import Response, Request, HTTPException, Depends, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from numpy import var
import ollama
import subprocess
import tempfile
import os
import pymysql
from google.oauth2 import id_token
from google.auth.transport import requests as google_requests
import requests as http_requests
from dotenv import load_dotenv
import jwt
from fastapi.responses import FileResponse
import random

import uuid
from fastapi import File, Form, UploadFile
import json
import base64
import fitz  # PyMuPDF
import re
import time
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Dict
from typing import Optional

LETTERS = ["a", "b", "c", "d"]

class LabSubmitIn(BaseModel):
    user_id: int
    id_lab: int
    code: str
    output: str = ""

class ProfileIn(BaseModel):
    user_id: int
    id_student: str
    name: str
    surname: str

class TermIn(BaseModel):
    semester: int      # 1 หรือ 2
    year: int          # เช่น 2569
    day_sob: str       # "2026-08-27" (YYYY-MM-DD)
    start_time: str    # "13:00"
    end_time: str      # "16:00"


app = FastAPI()
load_dotenv()

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")

JWT_SECRET = os.environ.get("JWT_SECRET", "") 
app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "https://kqsvw8m1-3000.asse.devtunnels.ms"
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

messages = []

@app.post("/chat")
async def chat(data: dict):
        question = data.get("message", "")
        messages.append({"role": "user", "content": question})

        def generate():
            full_response = ""
            stream = ollama.chat(
                model="gemma3:4b",
                messages=messages,
                stream=True
            )
            for chunk in stream:
                token = chunk["message"]["content"]
                full_response += token
                yield token

            messages.append({"role": "assistant", "content": full_response})

        return StreamingResponse(generate(), media_type="text/plain")


  
    # ---------------------------------------------------------
    # 1. เส้น API สำหรับ Compile อย่างเดียว (รวดเร็ว ไม่รอ AI)
    # ---------------------------------------------------------
@app.post("/compile")
async def compile_cpp(data: dict):
        code = data.get("code", "")

        try:
            with tempfile.TemporaryDirectory() as tmp:
                cpp_file = os.path.join(tmp, "main.cpp")
                exe_file = os.path.join(tmp, "main.exe")

                with open(cpp_file, "w", encoding="utf8") as f:
                    f.write(code)

                # 1. รัน g++ คอมไพล์โค้ด
                compile_result = subprocess.run(
                    ["g++", cpp_file, "-o", exe_file],
                    capture_output=True,
                    text=True
                )

                # 2. ถ้าเจอ Compile Error (คอมไพล์ไม่ผ่าน)
                if compile_result.returncode != 0:
                    raw_error = compile_result.stderr
                    return {
                        "success": False,
                        "error": raw_error,        # ส่ง Error ดิบๆ กลับไปให้ Flutter เก็บไว้
                        "output": ""
                    }

                # 3. ถ้าคอมไพล์ผ่าน -> สั่งรันไฟล์ .exe
                try:
                    run_result = subprocess.run(
                        [exe_file],
                        capture_output=True,
                        text=True,
                        timeout=5  # กันโค้ดติด Infinite Loop
                    )

                    return {
                        "success": True,
                        "output": run_result.stdout, 
                        "error": run_result.stderr,  # กรณีเกิด Runtime Error
                    }

                except subprocess.TimeoutExpired:
                    return {
                        "success": False,
                        "error": "Time Limit Exceeded: โปรแกรมใช้เวลานานเกินไป อาจมี Infinite Loop",
                        "output": ""
                    }

        except Exception as e:
            return {
                "success": False,
                "error": f"Server Exception: {str(e)}",
                "output": ""
            }

    # ---------------------------------------------------------
    # 2. เส้น API สำหรับให้ AI วิเคราะห์ Error (เรียกใช้เมื่อกดปุ่ม)
    # ---------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODELS = [
    m.strip().replace("models/", "")
    for m in os.environ.get(
        "GEMINI_MODELS",
        "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite",
    ).split(",")
    if m.strip()
]


def call_gemini(prompt: str):
    """ลองทีละรุ่นตามลำดับ คืน (ข้อความ, ข้อความ error ล่าสุด)"""
    last_err = ""
    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }
        try:
            r = http_requests.post(
                url,
                headers={"x-goog-api-key": GEMINI_API_KEY},
                json=body,
                timeout=10,
            )
        except Exception as e:
            last_err = f"{model}: {type(e).__name__}"
            print("Gemini error:", last_err)
            continue

        if r.status_code == 200:
            try:
                parts = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts).strip()
            except (KeyError, IndexError, TypeError):
                text = ""
            if text:
                print(f"Gemini OK: {model} ใช้เวลา {r.elapsed.total_seconds():.1f} วินาที")
                return text, ""
            last_err = f"{model}: ตอบกลับว่าง"
            print("Gemini error:", last_err)
            continue

        last_err = f"{model}: HTTP {r.status_code}"
        print("Gemini error:", last_err, r.text[:200])
        if r.status_code in (400, 401, 403):
            break  # คีย์/สิทธิ์ผิด ลองรุ่นอื่นก็ไม่ช่วย
    return "", last_err


@app.post("/useai")
def use_ai(data: dict):
    raw_error = data.get("error", "")
    code = data.get("code", "")

    if not raw_error:
        return {"success": False, "ai_explanation": "ไม่พบข้อความ Error สำหรับวิเคราะห์"}
    if not GEMINI_API_KEY:
        return {"success": False, "ai_explanation": "ยังไม่ได้ตั้ง GEMINI_API_KEY ใน .env"}

    prompt = (
        "คุณเป็นติวเตอร์ภาษา C ที่ใจดี สอนนักเรียนมือใหม่ที่เพิ่งเริ่มเรียนเขียนโปรแกรม\n"
        "ตอบเป็นภาษาไทย ใช้คำง่ายๆ ไม่ใช้ศัพท์ยากโดยไม่อธิบาย "
        "ถ้าต้องใช้ศัพท์เทคนิค ให้ใส่คำอธิบายสั้นๆ ในวงเล็บ\n"
        "ตอบตามหัวข้อนี้ ไม่เกิน 6 บรรทัดรวม:\n"
        "1) ปัญหาคืออะไร (อธิบายด้วยภาษาคนทั่วไป 1-2 ประโยค)\n"
        "2) เกิดที่บรรทัดไหน หรือตรงส่วนไหนของโค้ด\n"
        "3) วิธีแก้ (บอกแนวทาง และยกตัวอย่างบรรทัดที่แก้แล้วได้ "
        "แต่ไม่ต้องเขียนโปรแกรมทั้งหมดให้ )\n\n"
        f"ข้อความ Error จากคอมไพเลอร์:\n{raw_error}"
    )
    if code:
        prompt += f"\n\nโค้ดของนักเรียน:\n{code}"

    text, err = call_gemini(prompt)
    if text:
        return {"success": True, "ai_explanation": text}
    return {
        "success": False,
        "ai_explanation": "AI ไม่ว่างในขณะนี้ กรุณาลองใหม่อีกครั้งในอีกสักครู่",
    }





        #Database connection
        # ... (โค้ด app, CORS, และ API ของ Ollama / Compiler เดิมของคุณ) ...

    # ตั้งค่าการเชื่อมต่อ Database XAMPP
DB_CONFIG = {
        'host': 'localhost',
        'user': 'root',
        'password': '', # รหัสผ่าน XAMPP ปกติจะว่างเปล่า
        'database': 'testailearn', # 🔴 เปลี่ยนเป็นชื่อ Database ของคุณใน XAMPP
        'cursorclass': pymysql.cursors.DictCursor # สำคัญ! ตัวนี้ทำให้ผลลัพธ์ออกมาเป็น JSON (Dict) ทันที
    }

@app.get("/get_progress")
def get_progress():
        try:
            # 1. เชื่อมต่อฐานข้อมูล
            connection = pymysql.connect(**DB_CONFIG)
            
            with connection.cursor() as cursor:
                # 2. เขียนคำสั่ง SQL ดึงข้อมูลจากตารางของคุณ
                # 🔴 เปลี่ยน 'course_progress' เป็นชื่อตารางจริงของคุณ
                sql = "SELECT * FROM chapterlearn" 
                cursor.execute(sql)
                
                # 3. ดึงข้อมูลทั้งหมด
                result = cursor.fetchall()
                
            connection.close()

            # 4. ส่งกลับเป็น JSON 
            return {
                
                "data": result  # FastAPI จะแปลงก้อนนี้เป็น JSON Array ให้อัตโนมัติ
            }


        except Exception as e:
            return {
                "success": False, 
                "error": f"Database Error: {str(e)}"
            }

@app.get("/getlab/{lab_id}")
def get_lab(lab_id: str):
        try:
            # 1. เชื่อมต่อฐานข้อมูล
            connection = pymysql.connect(**DB_CONFIG)
            
            with connection.cursor() as cursor:
                # 2. เขียนคำสั่ง SQL ดึงข้อมูลจากตารางของคุณ
                # 🔴 เปลี่ยน 'course_progress' เป็นชื่อตารางจริงของคุณ
                sql = "SELECT * FROM lab WHERE lab_ofchapter = %s"
                cursor.execute(sql, (lab_id,))
                
                # 3. ดึงข้อมูลทั้งหมด
                result = cursor.fetchall()
                
            connection.close()

            # 4. ส่งกลับเป็น JSON 
            return {
                
                "data": result  # FastAPI จะแปลงก้อนนี้เป็น JSON Array ให้อัตโนมัติ
            }

        except Exception as e:
            return {
                "success": False, 
                "error": f"Database Error: {str(e)}"
            }
        
OTP_TTL = 120          # วินาที
RESEND_COOLDOWN = 60   # วินาที
MAX_ATTEMPTS = 5

SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_APP_PASSWORD = os.environ.get("SMTP_APP_PASSWORD", "")

def generate_code() -> str:
    return f"{secrets.randbelow(10000):04d}"

def hash_code(pending_token: str, code: str) -> str:
    return hashlib.sha256(f"{pending_token}:{code}".encode()).hexdigest()

def mask_email(email: str) -> str:
    local, domain = email.split("@", 1)
    return f"{local[0]}***@{domain}"

DEV_MODE = False

def send_otp_email(to_email: str, code: str):
    if DEV_MODE:
        print(f"[DEV] OTP for {to_email}: {code}")
        return
    msg = MIMEText(
        f"รหัสยืนยัน CodeLearn ของคุณคือ {code}\nรหัสนี้หมดอายุใน 2 นาที",
        "plain", "utf-8",
    )
    msg["Subject"] = "CodeLearn verification code"
    msg["From"] = SMTP_USER
    msg["To"] = to_email
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as s:
            s.starttls()
            s.login(SMTP_USER, SMTP_APP_PASSWORD)
            s.send_message(msg)
    except Exception as e:
        print("send_otp_email failed:", e)

GOOGLE_CLIENT_ID = "881235919126-ujqt791nd9jffe38udomnbbbg6ocgho3.apps.googleusercontent.com"
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
@app.post("/auth/google/code")
def google_login_code(data: dict):
    code = data.get("code", "")
    if not code:
        return {"success": False, "error": "ไม่พบ code"}

    try:
        # 1. แลก code เป็น token กับ Google
        token_res = http_requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": "postmessage",
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        token_json = token_res.json()
        if "id_token" not in token_json:
            return {"success": False, "error": f"แลก code ไม่สำเร็จ: {token_json}"}

        # 2. ตรวจ ID Token
        idinfo = id_token.verify_oauth2_token(
            token_json["id_token"],
            google_requests.Request(),
            GOOGLE_CLIENT_ID,
        )
        if not idinfo.get("email_verified"):
            return {"success": False, "error": "อีเมลยังไม่ได้รับการยืนยัน"}

        google_id = idinfo["sub"]
        email = idinfo["email"]
        name = idinfo.get("name", "")
        picture = idinfo.get("picture", "")

    except Exception as e:
        return {"success": False, "error": f"Google Error: {str(e)}"}

    try:
        # 3. บันทึกผู้ใช้ (หาจาก google_id หรือ email)
        connection = pymysql.connect(**DB_CONFIG)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT user_id FROM users WHERE google_id = %s OR email = %s "
                "ORDER BY (google_id = %s) DESC LIMIT 1",
                (google_id, email, google_id),
            )
            u = cursor.fetchone()
            if u:
                user_id = u["user_id"]
                # ไม่แตะ role / เติม google_id ให้แถวที่ยังไม่มีของจริง
                # ชื่ออัปเดตเฉพาะ role 0 (อาจารย์ role 1 ไม่ถูกเขียนทับ)
                cursor.execute(
                    """UPDATE users
                       SET google_id = IF(google_id IS NULL OR google_id = '' OR google_id LIKE 'seed-%%', %s, google_id),
                           picture = %s,
                           name = IF(role = 0, %s, name)
                       WHERE user_id = %s""",
                    (google_id, picture, name, user_id),
                )
            else:
                # ไม่เจอทั้ง google_id และ email = คนใหม่ role เริ่มต้นเป็น 0
                cursor.execute(
                    "INSERT INTO users (google_id, email, name, picture) VALUES (%s, %s, %s, %s)",
                    (google_id, email, name, picture),
                )
                user_id = cursor.lastrowid

            # 4. สร้าง OTP แล้วเก็บแบบแฮช
            pending_token = secrets.token_urlsafe(32)[:64]
            code_plain = generate_code()
            now = datetime.now()
            cursor.execute(
                """
                INSERT INTO otp_codes
                    (pending_token, user_id, code_hash, expires_at, last_sent_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (pending_token, user_id, hash_code(pending_token, code_plain),
                 now + timedelta(seconds=OTP_TTL), now),
            )
            connection.commit()
        connection.close()

        # 5. ส่งเมลไปที่อีเมลที่ Google ยืนยันแล้วเท่านั้น
        send_otp_email(email, code_plain)

        return {
            "success": True,
            "pending": True,
            "pending_token": pending_token,
            "email_masked": mask_email(email),
            "expires_in": OTP_TTL,
        }

    except Exception as e:
        return {"success": False, "error": f"OTP Error: {str(e)}"}

@app.post("/auth/otp/verify")
def otp_verify(data: dict, response: Response, request: Request):
    token = data.get("pending_token", "")
    code = str(data.get("code", ""))
    conn = pymysql.connect(**DB_CONFIG)
    try:
        with conn.cursor() as c:
            c.execute("SELECT * FROM otp_codes WHERE pending_token = %s", (token,))
            row = c.fetchone()
            if not row:
                return {"success": False, "error": "คำขอไม่ถูกต้อง กรุณาล็อกอินใหม่"}

            if datetime.now() > row["expires_at"]:
                c.execute("DELETE FROM otp_codes WHERE id = %s", (row["id"],))
                conn.commit()
                return {"success": False, "error": "รหัสหมดอายุ"}

            if row["attempts"] >= MAX_ATTEMPTS:
                c.execute("DELETE FROM otp_codes WHERE id = %s", (row["id"],))
                conn.commit()
                return {"success": False, "error": "กรอกผิดเกินกำหนด กรุณาล็อกอินใหม่"}

            if not hmac.compare_digest(row["code_hash"], hash_code(token, code)):
                c.execute("UPDATE otp_codes SET attempts = attempts + 1 WHERE id = %s", (row["id"],))
                conn.commit()
                return {"success": False, "error": "รหัสไม่ถูกต้อง"}

            c.execute("SELECT * FROM users WHERE user_id = %s", (row["user_id"],))
            user = c.fetchone()
            c.execute("DELETE FROM otp_codes WHERE id = %s", (row["id"],))
            conn.commit()

        if not user:
            return {"success": False, "error": "ไม่พบผู้ใช้ กรุณาล็อกอินใหม่"}

        uid = user["user_id"]
        user["id"] = uid

        if not JWT_SECRET:
            return {"success": False, "error": "เซิร์ฟเวอร์ยังไม่ได้ตั้ง JWT_SECRET"}
        jwt_token = jwt.encode(
            {
                "user_id": uid,
                "exp": datetime.now(timezone.utc) + timedelta(days=7),
            },
            JWT_SECRET,
            algorithm="HS256",
        )

        # ถ้าเว็บเปิดผ่าน https (ngrok / devtunnels) ต้องใช้ SameSite=None + Secure
        # ไม่งั้นเบราว์เซอร์ไม่ส่ง cookie ในคำขอข้ามโดเมน
        origin = request.headers.get("origin", "")
        remote = origin.startswith("https://")
        response.set_cookie(
            key="token",
            value=jwt_token,
            httponly=True,
            samesite="none" if remote else "lax",
            secure=remote,
            max_age=7 * 24 * 3600,
        )
        return {"success": True, "user": user}
    finally:
        conn.close()


@app.post("/auth/otp/resend")
def otp_resend(data: dict):
    token = data.get("pending_token", "")
    conn = pymysql.connect(**DB_CONFIG)
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT o.*, u.email FROM otp_codes o
                   JOIN users u ON u.user_id = o.user_id
                   WHERE o.pending_token = %s""",
                (token,),
            )
            row = c.fetchone()
            if not row:
                return {"success": False, "error": "คำขอไม่ถูกต้อง กรุณาล็อกอินใหม่"}

            now = datetime.now()
            if (now - row["last_sent_at"]).total_seconds() < RESEND_COOLDOWN:
                return {"success": False, "error": "ขอรหัสใหม่บ่อยเกินไป"}

            code_plain = generate_code()
            c.execute(
                """UPDATE otp_codes
                   SET code_hash = %s, expires_at = %s, last_sent_at = %s, attempts = 0
                   WHERE id = %s""",
                (hash_code(token, code_plain), now + timedelta(seconds=OTP_TTL), now, row["id"]),
            )
            conn.commit()
        send_otp_email(row["email"], code_plain)
        return {"success": True, "expires_in": OTP_TTL}
    finally:
        conn.close()

def get_conn():
    return pymysql.connect(**DB_CONFIG)


# ---------- 1) กลุ่มเรียน: เข้าห้องด้วยรหัส ----------
@app.post("/classes/join")
def join_class(data: dict):
    user_id = data.get("user_id")
    join_code = str(data.get("join_code", "")).strip().upper()
    if not user_id or not join_code:
        return {"success": False, "error": "ข้อมูลไม่ครบ"}

    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT * FROM class_groups WHERE join_code = %s", (join_code,))
            cls = c.fetchone()
            if not cls:
                return {"success": False, "error": "รหัสห้องเรียนไม่ถูกต้อง"}

            # INSERT IGNORE: ถ้าเคยเข้าแล้ว จะไม่เพิ่มซ้ำและไม่ error
            c.execute(
                "INSERT IGNORE INTO enrollments (user_id, class_group_id) VALUES (%s, %s)",
                (user_id, cls["id"]),
            )
            conn.commit()
            return {"success": True, "class": cls}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


# ---------- 2) กลุ่มเรียน: ออกจากห้อง ----------
@app.post("/classes/leave")
def leave_class(data: dict):
    user_id = data.get("user_id")
    class_group_id = data.get("class_group_id")
    if not user_id or not class_group_id:
        return {"success": False, "error": "ข้อมูลไม่ครบ"}

    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "DELETE FROM enrollments WHERE user_id = %s AND class_group_id = %s",
                (user_id, class_group_id),
            )
            conn.commit()
            return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


# ---------- 3) กลุ่มเรียน: รายวิชาของฉัน ----------
@app.get("/classes/my/{user_id}")
def my_classes(user_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT g.* FROM class_groups g
                   JOIN enrollments e ON e.class_group_id = g.id
                   WHERE e.user_id = %s
                   ORDER BY e.joined_at DESC""",
                (user_id,),
            )
            return {"success": True, "data": c.fetchall()}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


# ---------- 4) กลุ่มเรียน: รายละเอียดห้องเดียว ----------
@app.get("/classes/{class_id}")
def class_detail(class_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT * FROM class_groups WHERE id = %s", (class_id,))
            cls = c.fetchone()
            if not cls:
                return {"success": False, "error": "ไม่พบห้องเรียน"}
            return {"success": True, "class": cls}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


# ---------- 5) ภาค: กลางภาค / ปลายภาค ของห้องนี้ ----------
@app.get("/classes/{class_id}/sections")
def get_sections(class_id: int):
    conn = get_conn()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(
                """
                SELECT section_id as id, class_group_id, name,
                       day_sob,
                       TIME_FORMAT(start_sob_time, '%%H:%%i') AS start_sob_time,
                       TIME_FORMAT(end_sob_time, '%%H:%%i') AS end_sob_time
                FROM sections
                WHERE class_group_id = %s
                ORDER BY sort_order Asc
                """,
                (class_id,),
            )
            rows = cur.fetchall()
        for r in rows:
            r["day_sob"] = r["day_sob"].isoformat() if r["day_sob"] else None
        return {"success": True, "sections": rows}
    finally:
        conn.close()


# ---------- 6) บท: บทในภาคนี้ พร้อมสถานะติ๊กถูกของนักเรียน ----------
SLIDES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads", "slides")


@app.get("/chapters/{chapter_id}/slides")
def get_chapter_slides(chapter_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT slide_id, title, file_name
                   FROM slides
                   WHERE chapter_id = %s
                   ORDER BY slide_id""",
                (chapter_id,),
            )
            return {"success": True, "slides": c.fetchall()}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.get("/slides/{slide_id}/file")
def get_slide_file(slide_id: int, download: int = 0):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT file_name FROM slides WHERE slide_id = %s", (slide_id,))
            row = c.fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="ไม่พบสไลด์")

    # basename กันการใส่ path แปลกๆ ออกนอกโฟลเดอร์
    name = os.path.basename(row["file_name"])
    path = os.path.join(SLIDES_DIR, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์ PDF บนเซิร์ฟเวอร์")

    return FileResponse(
        path,
        media_type="application/pdf",
        filename=name,
        content_disposition_type="attachment" if download else "inline",
    )

# ---------- 7) ความคืบหน้า: บันทึกว่าส่ง Quiz / Lab แล้ว ----------
@app.post("/progress/update")
def update_progress(data: dict):
    user_id = data.get("user_id")
    chapter_id = data.get("chapter_id")
    quiz_done = 1 if data.get("quiz_done") else 0
    lab_done = 1 if data.get("lab_done") else 0
    if not user_id or not chapter_id:
        return {"success": False, "error": "ข้อมูลไม่ครบ"}

    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """INSERT INTO chapter_progress (user_id, chapter_id, quiz_done, lab_done)
                   VALUES (%s, %s, %s, %s)
                   ON DUPLICATE KEY UPDATE quiz_done = VALUES(quiz_done),
                                           lab_done  = VALUES(lab_done)""",
                (user_id, chapter_id, quiz_done, lab_done),
            )
            conn.commit()
            return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

def get_current_user(request: Request) -> int:
    token = request.cookies.get("token")
    if not token:
        raise HTTPException(status_code=401, detail="ยังไม่ได้ล็อกอิน")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="token ไม่ถูกต้องหรือหมดอายุ")
    return payload["user_id"]


@app.get("/auth/me")
def auth_me(user_id: int = Depends(get_current_user)):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT user_id, name, email, picture FROM users WHERE user_id = %s", (user_id,))
            user = c.fetchone()
        return {"success": True, "user": user}
    finally:
        conn.close()


@app.post("/auth/logout")
def auth_logout(response: Response, request: Request):
    remote = request.headers.get("origin", "").startswith("https://")
    response.delete_cookie(
        key="token",
        httponly=True,
        samesite="none" if remote else "lax",
        secure=remote,
    )
    return {"success": True}


@app.get("/sections/{section_id}/chapters")
def get_chapters(section_id: int, user_id: int = 0):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT ch.*,
                          COALESCE(p.quiz_done, 0) AS quiz_done,
                          COALESCE(p.lab_done, 0)  AS lab_done
                   FROM chapters ch
                   LEFT JOIN chapter_progress p
                          ON p.chapter_id = ch.id AND p.user_id = %s
                   WHERE ch.section_id = %s
                   ORDER BY ch.chapter_no""",
                (user_id, section_id),
            )
            return {"success": True, "data": c.fetchall()}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/chapters/{chapter_id}")
def get_chapter(chapter_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT ch.id, ch.chapter_no, ch.title, ch.section_id,
                          s.name AS section_name
                   FROM chapters ch
                   JOIN sections s ON s.section_id = ch.section_id
                   WHERE ch.id = %s""",
                (chapter_id,),
            )
            row = c.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบบทเรียน"}
        return {"success": True, "chapter": row}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
@app.get("/chapters/{chapter_id}/labs")
def get_chapter_labs(chapter_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "SELECT * FROM lab WHERE lab_ofchapter = %s",
                (chapter_id,),
            )
            return {"success": True, "labs": c.fetchall()}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/admin/teachers")
def list_teachers(): # 👈 ลบ Depends ออก
    conn = get_conn()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(
                """
                SELECT u.user_id AS id,
                       u.email,
                       u.name,
                       u.picture,
                       GROUP_CONCAT(DISTINCT cg.group_name
                                    ORDER BY cg.group_name SEPARATOR ', ') AS group_names,
                       GROUP_CONCAT(DISTINCT cg.term
                                    ORDER BY cg.term SEPARATOR ', ') AS term_list
                FROM users u
                LEFT JOIN class_groups cg ON cg.teacher_name = u.name
                WHERE u.role = 1
                GROUP BY u.user_id, u.email, u.name, u.picture
                ORDER BY u.name
                """
            )
            rows = cur.fetchall()
        return {"success": True, "data": rows}
    finally:
        conn.close()

@app.post("/admin/teachers")
def create_teacher(data: dict):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "INSERT INTO users (email, name, picture, role) VALUES (%s, %s, '', 1)",
                (data["email"], data["name"] + " " + data["surname"]),
            )
            conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
@app.get("/admin/class-groups2")
def list_class_groups():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT id, group_name, term,
                       teacher_name AS teacher,
                       	teacher_assist AS assistant
                FROM class_groups
                ORDER BY term, group_name
                """
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
    
    
# =========================================================
#  จัดการรหัสห้องเรียน (เวอร์ชันใหม่ — ใช้ชื่อ path แยก)
# =========================================================

@app.get("/admin/manage-code/class-groups")
def manage_code_list_class_groups():
    """ดึงรายการ class_groups ทั้งหมดสำหรับหน้าจัดการรหัสห้องเรียน"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT cg.id,
                       cg.join_code,
                       cg.group_name,
                       cg.term,
                       COALESCE(NULLIF(cg.teacher_name, ''), u.name, '') AS teacher,
                       COALESCE(NULLIF(cg.teacher_assist, ''), ua.name, '') AS assistant,
                       u.picture AS teacher_picture
                FROM class_groups cg
                LEFT JOIN users u  ON u.user_id = cg.teacher_id
                LEFT JOIN users ua ON ua.user_id = cg.assistant_id
                ORDER BY cg.term, cg.group_name
                """
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.delete("/admin/manage-code/class-groups/{class_id}")
def manage_code_delete_class_group(class_id: int):
    """ลบกลุ่มเรียนตาม id"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("DELETE FROM class_groups WHERE id = %s", (class_id,))
            if c.rowcount == 0:
                return {"success": False, "error": "ไม่พบกลุ่มเรียน"}
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.post("/admin/insert-class-groups")
def create_class_group(data: dict):
    join_code = str(random.randint(1000, 9999))
    teacher_id = data.get("teacher_id")
    assistant_id = data.get("assistant_id") or None
    if not teacher_id:
        return {"success": False, "error": "กรุณาเลือกอาจารย์ผู้สอน"}

    conn = get_conn()
    try:
        with conn.cursor() as c:
            def name_of(uid):
                if not uid:
                    return None
                c.execute("SELECT name FROM users WHERE user_id = %s AND role = 1", (uid,))
                r = c.fetchone()
                return r["name"] if r else None

            teacher_name = name_of(teacher_id)
            if not teacher_name:
                return {"success": False, "error": "ไม่พบอาจารย์ผู้สอน (ต้องเป็น role 1)"}
            assistant_name = name_of(assistant_id)
            if assistant_id and not assistant_name:
                return {"success": False, "error": "ไม่พบผู้ช่วยสอน (ต้องเป็น role 1)"}

            c.execute(
                """
                INSERT INTO class_groups
                (join_code, course_title, term, group_name,
                 teacher_name, teacher_id, teacher_assist, assistant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (join_code, data["detail"], data["term"], data["group_name"],
                 teacher_name, teacher_id, assistant_name, assistant_id),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
@app.get("/admin/terms")
def term_options():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT id_term, term FROM term ORDER BY id_term")
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
@app.get("/admin/teacher-options")
def teacher_options():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT user_id, name FROM users WHERE role = 1 ORDER BY name")
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.post("/admin/upload-file")
def upload_file(
    chapter_id: int = Form(...),
    term: str = Form(...),
    video_url: str = Form(""),
    file: UploadFile = File(None),
):
    if file is None:
        return {"success": False, "error": "กรุณาเลือกไฟล์ PDF"}
    if not file.filename.lower().endswith(".pdf"):
        return {"success": False, "error": "รองรับเฉพาะไฟล์ .pdf"}

    content = file.file.read()
    if len(content) > 50 * 1024 * 1024:
        return {"success": False, "error": "ไฟล์ใหญ่เกิน 50MB"}

    slides_dir = os.path.join(UPLOAD_DIR, "slides")
    os.makedirs(slides_dir, exist_ok=True)
    stored_name = uuid.uuid4().hex + ".pdf"
    with open(os.path.join(slides_dir, stored_name), "wb") as f:
        f.write(content)

    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                INSERT INTO slides (chapter_id, title, file_name, video_url, term)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (chapter_id, file.filename, stored_name, video_url or None, term),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


# =========================================================
#  Chapters — ตามเทอม / แก้ไข / ลบ
#  ใช้เฉพาะคอลัมน์จริงใน DB: id, section_id, chapter_no, title, quiz_due, lab_due
#  "สถานะ" = derived จาก quiz_questions (count > 0 → published, 0 → draft)
# =========================================================

@app.get("/admin/term-chapters")
def term_chapters(id_term: int):
    """ดึงบทเรียนในเทอม พร้อมจำนวน slide/lab/quiz (นับจริงจากตารางลูก)"""
    conn = get_conn()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as c:
            c.execute(
                """
                SELECT ch.id,
                       ch.section_id,
                       ch.chapter_no,
                       ch.title,
                       ch.quiz_due,
                       ch.lab_due,
                       s.name        AS section_name,
                       s.sort_order,
                       s.id_term,
                       (SELECT COUNT(*) FROM slides          WHERE chapter_id    = ch.id) AS slides_count,
                       (SELECT COUNT(*) FROM lab             WHERE lab_ofchapter = CAST(ch.id AS CHAR)) AS labs_count,
                       (SELECT COUNT(*) FROM quiz_questions  WHERE chapter_id    = ch.id) AS quiz_count
                FROM chapters ch
                JOIN sections s ON s.section_id = ch.section_id
                WHERE s.id_term = %s
                ORDER BY s.sort_order, ch.chapter_no
                """,
                (id_term,),
            )
            rows = c.fetchall()

        for r in rows:
            if r.get("quiz_due") is not None:
                r["quiz_due"] = r["quiz_due"].isoformat()
            if r.get("lab_due") is not None:
                r["lab_due"] = r["lab_due"].isoformat()
            r["slides_count"] = int(r.get("slides_count") or 0)
            r["labs_count"]   = int(r.get("labs_count")   or 0)
            r["quiz_count"]   = int(r.get("quiz_count")   or 0)
            # derived status
            r["status"] = "published" if r["quiz_count"] > 0 else "draft"

        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.put("/admin/chapter-update/{chapter_id}")
def update_chapter(chapter_id: int, data: dict):
    """แก้ไขบทเรียน — อนุญาตเฉพาะที่ยังไม่มีข้อสอบ (status='draft')"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT id FROM chapters WHERE id = %s", (chapter_id,))
            if not c.fetchone():
                return {"success": False, "error": "ไม่พบบทเรียน"}

            # ตรวจว่ามีข้อสอบแล้วหรือยัง
            c.execute(
                "SELECT COUNT(*) AS cnt FROM quiz_questions WHERE chapter_id = %s",
                (chapter_id,),
            )
            q = c.fetchone()
            if q and int(q["cnt"]) > 0:
                return {
                    "success": False,
                    "error": "แก้ไขได้เฉพาะบทเรียนที่ยังไม่มีข้อสอบ (สถานะร่าง)",
                }

            # validate
            title = data.get("title")
            chapter_no = data.get("chapter_no")

            if title is not None and not str(title).strip():
                return {"success": False, "error": "กรุณากรอกชื่อบทเรียน"}

            if chapter_no is not None:
                try:
                    chapter_no = int(chapter_no)
                    if chapter_no < 1:
                        raise ValueError
                except (TypeError, ValueError):
                    return {"success": False, "error": "ลำดับบทไม่ถูกต้อง"}

            fields, params = [], []
            if title is not None:
                fields.append("title = %s"); params.append(str(title).strip())
            if chapter_no is not None:
                fields.append("chapter_no = %s"); params.append(chapter_no)
            if "quiz_due" in data:
                fields.append("quiz_due = %s"); params.append(data.get("quiz_due") or None)
            if "lab_due" in data:
                fields.append("lab_due = %s");  params.append(data.get("lab_due")  or None)

            if not fields:
                return {"success": False, "error": "ไม่มีข้อมูลที่จะแก้ไข"}

            params.append(chapter_id)
            c.execute(
                f"UPDATE chapters SET {', '.join(fields)} WHERE id = %s",
                tuple(params),
            )
            conn.commit()

            # คืน chapter ที่อัปเดต
            c.execute(
                """
                SELECT id, section_id, chapter_no, title, quiz_due, lab_due
                FROM chapters WHERE id = %s
                """,
                (chapter_id,),
            )
            updated = c.fetchone()
            if updated:
                if updated.get("quiz_due") is not None:
                    updated["quiz_due"] = updated["quiz_due"].isoformat()
                if updated.get("lab_due") is not None:
                    updated["lab_due"] = updated["lab_due"].isoformat()

            return {"success": True, "chapter": updated}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.delete("/admin/chapter-delete/{chapter_id}")
def delete_chapter(chapter_id: int):
    """ลบบทเรียน — อนุญาตเฉพาะที่ยังไม่มีข้อสอบ"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT id FROM chapters WHERE id = %s", (chapter_id,))
            if not c.fetchone():
                return {"success": False, "error": "ไม่พบบทเรียน"}

            # ห้ามลบถ้ามีข้อสอบ
            c.execute(
                "SELECT COUNT(*) AS cnt FROM quiz_questions WHERE chapter_id = %s",
                (chapter_id,),
            )
            q = c.fetchone()
            if q and int(q["cnt"]) > 0:
                return {
                    "success": False,
                    "error": "ไม่สามารถลบได้ เนื่องจากมีข้อสอบอยู่ในบทเรียนนี้",
                }

            # ลบข้อมูลลูก (ใช้ lab_ofchapter เป็น varchar)
            c.execute("DELETE FROM slides           WHERE chapter_id    = %s", (chapter_id,))
            c.execute("DELETE FROM lab              WHERE lab_ofchapter = %s", (str(chapter_id),))
            c.execute("DELETE FROM chapter_progress WHERE chapter_id    = %s", (chapter_id,))
            c.execute("DELETE FROM chapters         WHERE id            = %s", (chapter_id,))
            conn.commit()
            return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()




@app.post("/admin/train-ai/upload")
def upload_train_ai(files: list[UploadFile] = File(...)):
    # ตรวจทุกไฟล์ก่อน ถ้ามีไฟล์ไม่ผ่านจะไม่บันทึกเลย
    items = []
    for file in files:
        name = os.path.basename(file.filename)
        if not name.lower().endswith(".pdf"):
            return {"success": False, "error": f"{name} ไม่ใช่ไฟล์ .pdf"}
        content = file.file.read()
        if len(content) > 50 * 1024 * 1024:
            return {"success": False, "error": f"{name} ใหญ่เกิน 50MB"}
        items.append((name, content))

    train_dir = os.path.join(UPLOAD_DIR, "trainAI")
    os.makedirs(train_dir, exist_ok=True)

    conn = get_conn()
    try:
        with conn.cursor() as c:
            for name, content in items:
                stored_name = uuid.uuid4().hex[:8] + "_" + name
                with open(os.path.join(train_dir, stored_name), "wb") as f:
                    f.write(content)
                c.execute(
                    "INSERT INTO trainpdf (filename) VALUES (%s)",
                    (stored_name,),
                )
        conn.commit()
        return {"success": True, "count": len(items)}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()



@app.get("/admin/chapter-options")
def chapter_options():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT chapters.id, chapters.chapter_no, chapters.title,
                       sections.name AS section_name
                FROM chapters
                JOIN sections ON sections.section_id = chapters.section_id
                ORDER BY sections.sort_order, chapters.chapter_no
                """
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/admin/labs")
def list_labs():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT id_lab, namelab, lab_ofchapter
                FROM lab
                ORDER BY lab_ofchapter, id_lab
                """
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.post("/admin/labs")
def create_lab(data: dict):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "INSERT INTO lab (labchapter, namelab, detail, lab_ofchapter) VALUES (%s, %s, %s, %s)",
                (data["chapter_no"], data["namelab"], data["detail"], data["chapter_id"]),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/admin/quiz-questions")
def list_quiz_questions():
    conn = get_conn()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as c:
            c.execute(
                """
                SELECT q.question_id, q.chapter_id, q.question,
                       ch.chapter_no, ch.title AS chapter_title,
                       s.name AS section_name,
                       g.term
                FROM quiz_questions q
                LEFT JOIN chapters ch ON ch.id = q.chapter_id
                LEFT JOIN sections s ON s.section_id = ch.section_id
                LEFT JOIN class_groups g ON g.id = s.class_group_id
                ORDER BY g.term, s.sort_order, ch.chapter_no, q.question_id
                """
            )
            return {"success": True, "data": c.fetchall()}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
        
QUIZ_UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads", "quiz")

os.makedirs(QUIZ_UPLOAD_DIR, exist_ok=True)
app.mount("/uploads/quiz", StaticFiles(directory=QUIZ_UPLOAD_DIR), name="quiz_images")





def save_quiz_image(f):
    """บันทึกรูปลง uploads/quiz คืนค่า (ชื่อไฟล์ที่เก็บ, ข้อความ error)"""
    if not f or not f.filename:
        return None, None
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg"):
        return None, "รองรับเฉพาะไฟล์ .png .jpg .jpeg"
    limit = 50 * 1024 * 1024
    data = f.file.read(limit + 1)
    if len(data) > limit:
        return None, "ไฟล์ใหญ่เกิน 50MB"
    os.makedirs(QUIZ_UPLOAD_DIR, exist_ok=True)
    name = uuid.uuid4().hex + ext
    with open(os.path.join(QUIZ_UPLOAD_DIR, name), "wb") as out:
        out.write(data)
    return name, None


@app.post("/admin/quiz-questions")
def create_quiz_question(
    chapter_id: int = Form(...),
    question: str = Form(...),
    choice_type: str = Form("text"),
    choice_a: str = Form(""),
    choice_b: str = Form(""),
    choice_c: str = Form(""),
    choice_d: str = Form(""),
    correct_choice: str = Form(...),
    explanation: str = Form(""),
    explanation_wrong: str = Form(""),
    image: UploadFile | None = File(None),
    choice_image_a: UploadFile | None = File(None),
    choice_image_b: UploadFile | None = File(None),
    choice_image_c: UploadFile | None = File(None),
    choice_image_d: UploadFile | None = File(None),
):
    if choice_type not in ("text", "image"):
        return {"success": False, "error": "ชนิดตัวเลือกไม่ถูกต้อง"}
    if correct_choice not in ("a", "b", "c", "d"):
        return {"success": False, "error": "คำตอบที่ถูกต้องไม่ถูกต้อง"}

    saved = []  # ไฟล์ที่เพิ่งเก็บ ไว้ลบทิ้งถ้าบันทึกไม่สำเร็จ

    def cleanup():
        for n in saved:
            try:
                os.remove(os.path.join(QUIZ_UPLOAD_DIR, n))
            except OSError:
                pass

    # รูปโจทย์ (ถ้ามี)
    image_file, err = save_quiz_image(image)
    if err:
        return {"success": False, "error": err}
    if image_file:
        saved.append(image_file)

    choices = {"a": choice_a, "b": choice_b, "c": choice_c, "d": choice_d}

    # ถ้าตัวเลือกเป็นรูป: เก็บไฟล์แล้วใส่ชื่อไฟล์ลงช่อง choice_x แทนข้อความ
    if choice_type == "image":
        for letter, f in (("a", choice_image_a), ("b", choice_image_b),
                          ("c", choice_image_c), ("d", choice_image_d)):
            name, err = save_quiz_image(f)
            if err:
                cleanup()
                return {"success": False, "error": err}
            if name:
                saved.append(name)
            choices[letter] = name or ""

    if not choices[correct_choice]:
        cleanup()
        return {"success": False, "error": "คำตอบที่ถูกต้องต้องเป็นตัวเลือกที่มีข้อมูล"}

    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "INSERT INTO quiz_questions (chapter_id, question, choice_type, choice_a, choice_b, "
                "choice_c, choice_d, correct_choice, image_file, explanation, explanation_wrong) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (chapter_id, question, choice_type, choices["a"], choices["b"], choices["c"],
                 choices["d"], correct_choice, image_file, explanation, explanation_wrong),
            )
            conn.commit()
        return {"success": True}
    except Exception as e:
        cleanup()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/admin/train-pdfs")
def list_train_pdfs():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "SELECT id_file, filename, created_at FROM trainpdf ORDER BY id_file DESC"
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

# =====================================================
#  สร้างโจทย์ด้วย AI จากเอกสาร (trainpdf)
# =====================================================
TRAIN_DIR = os.path.join(UPLOAD_DIR, "trainAI")

MAX_DOC_CHARS = 60000      # ข้อความรวมที่ส่งให้ AI ยิ่งน้อยยิ่งเร็ว (เดิม 700000)
MAX_IMAGES = 10            # จำนวนภาพแนบสูงสุด (เดิม 8)
IMAGE_DPI = 80             # ความละเอียดภาพ (เดิม 110)
GEMINI_TIMEOUT = (10, 120)  # (รอเชื่อมต่อ, รอคำตอบ) วินาที ต่อ 1 โมเดล (เดิม 180)

# ตัวควบอักษร (ligature) ใน PDF เช่น ﬃ ให้แปลงกลับเป็น ffi
# ห้ามใช้ NFKC เพราะจะทำให้สระ "ำ" ในภาษาไทยเพี้ยน
LIGATURES = str.maketrans(
    {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}
)


def content_image_xrefs(doc):
    """xref ของรูปที่เป็นเนื้อหาจริง
    ตัดรูปเล็ก (โลโก้/ไอคอน) และรูปที่ซ้ำเกือบทุกหน้า (พื้นหลังสไลด์) ออก"""
    pages_of = {}
    for i, page in enumerate(doc):
        for img in page.get_images(full=True):
            xref, w, h = img[0], img[2], img[3]
            if w < 200 or h < 150:
                continue
            pages_of.setdefault(xref, set()).add(i)
    n = max(len(doc), 1)
    keep = set()
    for xref, pgs in pages_of.items():
        if len(pgs) >= 3 and len(pgs) / n > 0.3:
            continue  # ซ้ำเกือบทุกหน้า = พื้นหลัง
        keep.add(xref)
    return keep


def page_has_content_image(page, keep):
    return any(img[0] in keep for img in page.get_images(full=True))


def pdf_to_markdown(pdf_path):
    """ถอดข้อความทุกหน้าเป็น markdown แบ่งด้วย ## หน้า N"""
    doc = fitz.open(pdf_path)
    keep = content_image_xrefs(doc)
    parts = []
    total = 0
    for i, page in enumerate(doc, start=1):
        text = page.get_text().translate(LIGATURES).strip()
        total += len(text)
        note = ""
        if page_has_content_image(page, keep):
            note = "\n(หน้านี้มีรูปภาพ ข้อความด้านบนไม่รวมเนื้อหาในรูป)"
        parts.append(f"## หน้า {i}\n{text}{note}")
    n = len(doc)
    doc.close()
    if n == 0 or total / n < 50:
        raise ValueError("ไฟล์นี้น่าจะเป็นไฟล์สแกน ดึงข้อความไม่ได้")
    return "\n\n".join(parts)


def get_doc_text(filename):
    """อ่านจากไฟล์ .md ถ้ามี ไม่งั้นสร้างจาก PDF แล้วเก็บไว้ข้างไฟล์ PDF"""
    pdf_path = os.path.join(TRAIN_DIR, os.path.basename(filename))
    md_path = os.path.splitext(pdf_path)[0] + ".md"
    if os.path.isfile(md_path):
        with open(md_path, "r", encoding="utf-8") as f:
            return f.read()
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"ไม่พบไฟล์ {filename} บนเซิร์ฟเวอร์")
    text = pdf_to_markdown(pdf_path)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)
    return text


def trim_pages(text, budget, start_page=1):
    """เริ่มเก็บจากหน้า start_page จนเต็มงบตัวอักษร คืน (ข้อความ, เลขหน้าสุดท้ายที่เก็บไว้)"""
    pages = re.split(r"\n\n(?=## หน้า \d+\n)", text)
    kept, size, last_no = [], 0, start_page - 1
    for p in pages:
        m = re.match(r"## หน้า (\d+)\n", p)
        if not m or int(m.group(1)) < start_page:
            continue
        if kept and size + len(p) > budget:
            break
        kept.append(p)
        size += len(p)
        last_no = int(m.group(1))
    return "\n\n".join(kept), last_no


MIN_W_PT = 90        # ความกว้างขั้นต่ำของรูปที่วางจริงบนหน้า (หน่วย pt)
MIN_H_PT = 60        # ความสูงขั้นต่ำ
MAX_PAGE_RATIO = 0.80  # รูปที่กินพื้นที่เกินนี้ถือเป็นพื้นหลัง/หน้าปก
MERGE_GAP = 8        # รูปที่ห่างกันไม่เกินนี้ (pt) ให้รวมเป็นกรอบเดียว
CLIP_PAD = 4         # เผื่อขอบกันตัดเฉียดเนื้อหา


def merge_rects(rects, gap=MERGE_GAP):
    """รวมกรอบที่ซ้อนทับ/อยู่ติดกันให้เป็นกรอบเดียว (ใช้แก้รูปที่ถูกหั่นเป็นชิ้น)"""
    rects = [fitz.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        result = []
        while rects:
            a = rects.pop()
            i = 0
            while i < len(rects):
                grown = fitz.Rect(a.x0 - gap, a.y0 - gap, a.x1 + gap, a.y1 + gap)
                if grown.intersects(rects[i]):
                    a = a | rects.pop(i)
                    changed = True
                else:
                    i += 1
            result.append(a)
        rects = result
    return rects


def render_image_pages(pdf_path, max_images, first_page, last_page):
    """ครอปรูปเนื้อหาจริง: รวมชิ้นที่ติดกัน, ตัดเศษเล็ก, ตัดรูปเต็มหน้า
    คืน list ของ (เลขหน้า, ลำดับรูปในหน้า เริ่ม 0, bytes)"""
    doc = fitz.open(pdf_path)
    keep = content_image_xrefs(doc)
    out = []
    for i, page in enumerate(doc, start=1):
        if i < first_page:
            continue
        if i > last_page or len(out) >= max_images:
            break

        page_area = page.rect.width * page.rect.height
        rects = []
        for img in page.get_images(full=True):
            xref = img[0]
            if xref not in keep:
                continue
            try:
                for r in page.get_image_rects(xref):   # เอาทุกตำแหน่ง ไม่ใช่แค่ [0]
                    r = r & page.rect
                    if not r.is_empty:
                        rects.append(r)
            except Exception:
                continue

        merged = merge_rects(rects)
        merged.sort(key=lambda r: (round(r.y0), r.x0))  # เรียงบน->ล่าง ซ้าย->ขวา

        idx = 0
        for r in merged:
            if r.width < MIN_W_PT or r.height < MIN_H_PT:
                continue                                   # เศษเล็ก
            if (r.width * r.height) / page_area > MAX_PAGE_RATIO:
                continue                                   # พื้นหลัง/หน้าปก
            clip = fitz.Rect(r.x0 - CLIP_PAD, r.y0 - CLIP_PAD,
                             r.x1 + CLIP_PAD, r.y1 + CLIP_PAD) & page.rect
            pix = page.get_pixmap(dpi=IMAGE_DPI, clip=clip)
            try:
                data = pix.tobytes("jpeg", jpg_quality=70)
            except TypeError:
                data = pix.tobytes("jpeg")
            out.append((i, idx, data))
            idx += 1
            if len(out) >= max_images:
                break
    doc.close()
    return out

def thinking_config(model):
    """ปิด/ลดการคิดของโมเดลเพื่อให้ตอบเร็ว"""
    if "2.5" in model and "pro" not in model:
        return {"thinkingBudget": 0}
    return None


def call_gemma_local(prompt, images):
    """fallback: ยิงทีละข้อเพื่อความชัวร์"""
    import re, random  # 👈 import random เพิ่ม
    
    # หาจำนวนข้อจาก prompt เช่น "จำนวน 10 ข้อ"
    match = re.search(r'จำนวน (\d+) ข้อ', prompt)
    count = int(match.group(1)) if match else 10

    # ดึงเอกสารออกมา
    head, sep, doc = prompt.partition("===== เอกสาร =====")
    doc_text = doc[:4000]  # ตัดแค่ 4000 ตัวอักษร

    all_questions = []
    seen_questions = set() # 👈 ตัวแปรเก็บโจทย์ที่เคยสร้างไปแล้ว
    
    print(f"🤖 กำลังใช้ Gemma สร้างข้อสอบทีละข้อ ({count} ข้อ)...")
    
    attempts = 0
    # 👇 เปลี่ยนจาก for เป็น while เพื่อให้มันสร้างจนกว่าจะครบ (หรือจนกว่าจะพยายามเกิน 2 เท่า)
    while len(all_questions) < count and attempts < count * 2:
        attempts += 1
        
        single_prompt = f"""คุณเป็นอาจารย์ภาษา C จงออกข้อสอบปรนัย 1 ข้อ จากเนื้อหาด้านล่าง
สร้างข้อสอบที่แตกต่างจากเดิมโดยสิ้นเชิง (ห้ามถามซ้ำประเด็นเดิม)
ตอบเป็น JSON object เดี่ยวๆ เท่านั้น (ไม่ต้องมี [ ] ครอบ) โดยมีฟิลด์:
"question": โจทย์,
"choices": [ตัวเลือก 4 ข้อ],
"answer": ลำดับตัวเลือกที่ถูก (เริ่มที่ 0),
"explanation": อธิบายข้อถูก,
"explanation_wrong": อธิบายข้อผิด

เอกสาร:
{doc_text}
"""
        try:
            print(f"  - กำลังสร้างข้อที่ {len(all_questions) + 1}/{count}...")
            res = ollama.chat(
                model="gemma3:4b",
                messages=[{"role": "user", "content": single_prompt}],
                format="json",
                options={
                    "temperature": 0.8,  # 👈 เพิ่มความสร้างสรรค์
                    "seed": random.randint(1, 999999), # 👈 บังคับให้ Random ผลลัพธ์ใหม่ทุกครั้ง
                    "num_ctx": 4096, 
                    "num_predict": 1000
                },
            )
            text = res["message"]["content"].strip()
            
            # ซ่อม JSON ถ้าจำเป็น
            raw_json = ""
            if text.startswith("{") and text.endswith("}"):
                raw_json = text
            else:
                match_obj = re.search(r'\{.*\}', text, re.DOTALL)
                if match_obj:
                    raw_json = match_obj.group(0)
            
            # 👇 เช็กว่าซ้ำกับข้อเก่าที่สร้างไปแล้วหรือเปล่า
            if raw_json:
                import json
                try:
                    parsed = json.loads(raw_json)
                    q_text = parsed.get("question", "").strip()
                    if q_text in seen_questions:
                        print(f"    ⚠️ โจทย์ซ้ำ (ข้าม): {q_text[:30]}...")
                        continue # ถ้าซ้ำ ให้วนลูปใหม่
                    
                    seen_questions.add(q_text)
                    all_questions.append(raw_json)
                except:
                    pass
                    
        except Exception as e:
            print(f"  ❌ ข้อที่ {len(all_questions) + 1} ล้มเหลว: {e}")

    if not all_questions:
        return "", "Gemma สร้างไม่ได้เลย"

    # รวมเป็น JSON Array
    combined = "[" + ",".join(all_questions) + "]"
    return combined, ""




def call_gemini_quiz(prompt, images, is_image_mode=False):
    """ส่งข้อความ + ภาพ ให้ Gemini ตอบเป็น JSON คืน (ข้อความ, error)"""
    parts = [{"text": prompt}]
    for ref, img in images:
        parts.append({"text": f"ภาพของหน้า {ref}:"})
        parts.append({"inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(img).decode(),
        }})

    last_err = ""
    for attempt in range(2):
        if attempt:
            time.sleep(2)
        for model in GEMINI_MODELS:
            think = thinking_config(model)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            for use_think in ((True, False) if think else (False,)):
                gen = {"temperature": 0.3, "responseMimeType": "application/json"}
                if use_think:
                    gen["thinkingConfig"] = think
                body = {"contents": [{"parts": parts}], "generationConfig": gen}
                try:
                    r = http_requests.post(
                        url, headers={"x-goog-api-key": GEMINI_API_KEY},
                        json=body, timeout=GEMINI_TIMEOUT,
                    )
                except Exception as e:
                    last_err = f"{model}: {type(e).__name__}"
                    print("Gemini quiz error:", last_err)
                    break

                if r.status_code == 200:
                    try:
                        ps = r.json()["candidates"][0]["content"]["parts"]
                        text = "".join(p.get("text", "") for p in ps).strip()
                    except (KeyError, IndexError, TypeError):
                        text = ""
                    if text:
                        print(f"Gemini quiz OK: {model} thinking={'on' if use_think else 'off'} ใช้เวลา {r.elapsed.total_seconds():.1f} วินาที")
                        return text, ""
                    last_err = f"{model}: ตอบกลับว่าง"
                    break

                last_err = f"{model}: HTTP {r.status_code}"
                print("Gemini quiz error:", last_err, r.text[:200])
                if r.status_code == 400 and use_think:
                    continue
                if r.status_code in (401, 403):
                    break
                break

    # =====================================================
    # 👇 Fallback ไปใช้ Gemma 3 4B (ปรับ Prompt ให้เป็นข้อความล้วน)
    # =====================================================
    print("🚨 Gemini ล่มทั้งหมด! สลับไปใช้ Gemma 3 4B บนเครื่อง...")
    
    local_prompt = prompt
    if is_image_mode:
        # ถ้าเป็นโหมดรูปภาพ ให้เปลี่ยนคำสั่งเป็นเรื่องข้อความล้วน เพื่อไม่ให้ Gemma สับสน
        local_prompt = local_prompt.replace(
            "ทุกข้อต้องใช้ภาพ โดยออกผสมกัน 2 แบบ ประมาณครึ่งต่อครึ่ง:", 
            "ให้ออกข้อสอบแบบตัวเลือกเป็นข้อความล้วน:"
        )
        import re
        local_prompt = re.sub(r'  แบบ A.*?null\n', '', local_prompt)
        local_prompt = re.sub(r'  แบบ B.*?null\n', '', local_prompt)
        local_prompt = re.sub(r'ในแบบ B.*?B\n', '', local_prompt)
        local_prompt = re.sub(r'ภาพเดียวกัน.*?ประเด็น\n', '', local_prompt)
        local_prompt = local_prompt.replace('"image_ref": อ้างอิงภาพ (แบบ A) หรือ null,', '"image_ref": null,')
        local_prompt = local_prompt.replace('"choice_images": [อ้างอิงภาพ...] (แบบ B) หรือ null', '"choice_images": null')
        local_prompt += "\n(หมายเหตุระบบ: ให้สร้างข้อสอบแบบตัวเลือกเป็นข้อความล้วนเท่านั้น)"

    text, err = call_gemma_local(local_prompt, []) # ไม่ต้องส่งรูปให้ Gemma แล้ว
    if text:
        print("✅ Gemma local ทำงานสำเร็จ")
        return text, ""
        
    print("❌ Gemma local ล้มเหลว:", err)
    return "", f"{last_err} | {err}"


@app.post("/admin/quiz-ai/generate")
def generate_quiz_ai(data: dict):
    if not GEMINI_API_KEY:
        return {"success": False, "error": "ยังไม่ได้ตั้ง GEMINI_API_KEY ใน .env"}

    file_ids = data.get("file_ids") or []
    if not file_ids:
        return {"success": False, "error": "กรุณาเลือกเอกสารอย่างน้อย 1 ไฟล์"}
    try:
        count = max(1, min(int(data.get("count", 10)), 20))
    except (TypeError, ValueError):
        count = 10

    choice_type = data.get("choice_type", "text")
    if choice_type not in ("text", "image"):
        choice_type = "text"
    image_mode = choice_type == "image"
    with_images = image_mode

    try:
        start_page = max(1, int(data.get("start_page", 1)))
    except (TypeError, ValueError):
        start_page = 1

    t0 = time.time()

    # 1) หาชื่อไฟล์จากตาราง trainpdf
    names = []
    conn = get_conn()
    try:
        with conn.cursor() as c:
            for fid in file_ids:
                c.execute("SELECT filename FROM trainpdf WHERE id_file = %s", (fid,))
                row = c.fetchone()
                if not row:
                    return {"success": False, "error": f"ไม่พบเอกสาร id {fid}"}
                names.append(row["filename"])
    finally:
        conn.close()

    # 2) ถอดข้อความ + เตรียมภาพ
    doc_text = ""
    images = []
    budget = MAX_DOC_CHARS // len(names)
    try:
        for k, name in enumerate(names, start=1):
            text, last_page = trim_pages(get_doc_text(name), budget, start_page)
            doc_text += f"\n\n# ไฟล์ {k}: {name}\n" + text
            if with_images and len(images) < MAX_IMAGES:
                pdf_path = os.path.join(TRAIN_DIR, os.path.basename(name))
                for page_no, idx, img in render_image_pages(
                    pdf_path, MAX_IMAGES - len(images), start_page, last_page
                ):
                    ref = f"{k}:{page_no}" if idx == 0 else f"{k}:{page_no}.{idx + 1}"
                    images.append((ref, img))
    except Exception as e:
        return {"success": False, "error": f"อ่านเอกสารไม่สำเร็จ: {str(e)}"}
    t1 = time.time()

    if image_mode and not images:
        return {
            "success": False,
            "error": f"ไม่พบรูปภาพในเอกสารช่วงที่อ่าน (เริ่มหน้า {start_page}) "
                     "ลองเปลี่ยนเอกสาร หรือเลือกตัวเลือกแบบข้อความ",
        }

    # 3) สร้าง prompt
    if not image_mode:
        prompt = (
            f"คุณเป็นอาจารย์สอนภาษา C ออกข้อสอบปรนัยจำนวน {count} ข้อ จากเนื้อหาในเอกสารด้านล่างเท่านั้น\n"
            "ตอบเป็นภาษาไทย ตัวเลือก 4 ข้อ (ข้อจริง/เท็จใช้ 2 ตัวเลือกได้) มีคำตอบถูกเพียงข้อเดียว\n"
            "ไม่มีภาพแนบ ห้ามออกข้อที่ต้องดูรูป\n"
            "ตอบเป็น JSON array เท่านั้น แต่ละข้อมีฟิลด์:\n"
            '  "question": โจทย์,\n'
            '  "choices": [ตัวเลือก...],\n'
            '  "answer": ลำดับตัวเลือกที่ถูก เริ่มที่ 0,\n'
            '  "explanation": อธิบายว่าทำไมข้อที่ถูกจึงถูก (สั้น 1-2 ประโยค),\n'
            '  "explanation_wrong": อธิบายว่าข้อที่ผิดผิดเพราะอะไร (สั้น 1-2 ประโยค)\n'
        )
    else:
        refs = ", ".join(ref for ref, _ in images)
        prompt = (
            f"คุณเป็นอาจารย์สอนภาษา C ออกข้อสอบปรนัยจำนวน {count} ข้อ จากเนื้อหาในเอกสารด้านล่างเท่านั้น\n"
            "ตอบเป็นภาษาไทย มีคำตอบถูกเพียงข้อเดียว\n"
            f"มีภาพจากเอกสารแนบมา (อ้างอิง: {refs} รูปแบบ ไฟล์:หน้า หรือ ไฟล์:หน้า.ลำดับรูป)\n"
            "ทุกข้อต้องใช้ภาพ โดยออกผสมกัน 2 แบบ ประมาณครึ่งต่อครึ่ง:\n"
            '  แบบ A (โจทย์มีรูปประกอบ): ใส่ "image_ref" เป็นอ้างอิงของภาพ เขียนโจทย์ให้อ้างถึง "ภาพที่แนบ" '
            '"choices" เป็นข้อความ 4 ข้อ และ "choice_images" เป็น null\n'
            '  แบบ B (ตัวเลือกเป็นรูป): ถามให้เลือกภาพที่ตรงกับคำอธิบาย (เช่น "ภาพใดแสดง ...") '
            'ใส่ "choice_images" เป็นอ้างอิงของภาพ 2-4 ภาพที่ต่างกัน (ภาพที่ถูกต้องรวมอยู่ด้วย) '
            '"choices" เป็น [] และ "image_ref" เป็น null\n'
            "ในแบบ B ห้ามใช้ภาพเดียวกันซ้ำในข้อเดียวกัน ถ้ามีภาพแนบน้อยกว่า 2 ภาพ ห้ามออกแบบ B\n"
            "ภาพเดียวกันใช้ซ้ำข้ามข้อได้ แต่ต้องถามคนละประเด็น\n"
            "ตอบเป็น JSON array เท่านั้น แต่ละข้อมีฟิลด์:\n"
            '  "question": โจทย์,\n'
            '  "choices": [ตัวเลือกข้อความ...] (แบบ B ให้เป็น []),\n'
            '  "answer": ลำดับตัวเลือกที่ถูก เริ่มที่ 0 (แบบ B นับตามลำดับใน choice_images),\n'
            '  "explanation": อธิบายว่าทำไมข้อที่ถูกจึงถูก (สั้น 1-2 ประโยค),\n'
            '  "explanation_wrong": อธิบายว่าข้อที่ผิดผิดเพราะอะไร (สั้น 1-2 ประโยค),\n'
            '  "image_ref": อ้างอิงภาพ (แบบ A) หรือ null,\n'
            '  "choice_images": [อ้างอิงภาพ...] (แบบ B) หรือ null\n'
        )
    prompt += f"\n===== เอกสาร =====\n{doc_text}"

    # 4) เรียก Gemini/Groq/Gemma
    # 👇 สำคัญมาก: ต้องส่ง is_image_mode ไปด้วย เพื่อให้ฟังก์ชันรู้ว่าต้องทำยังไงเวลา Fallback
    text, err = call_gemini_quiz(prompt, images, is_image_mode=image_mode)
    t2 = time.time()
    
    if not text:
        return {"success": False, "error": f"AI ไม่ตอบกลับ ({err})"}

    # =====================================================
    # 5) ซ่อมแซมและแกะ JSON (ทนทานต่อ AI ตอบผิดรูปแบบ)
    # =====================================================
    text = text.strip()
    text = text.replace("```json", "").replace("```", "").strip()
    
    # ถ้า AI ตอบเป็น Object เดี่ยวๆ มา ให้เติม [ ] ครอบให้เป็น Array
    if text.startswith("{") and text.endswith("}"):
        text = f"[{text}]"
        
    # ถ้ามีคำพูดอื่นปนมา ให้ใช้ Regex ดึงเฉพาะก้อน Array [ ... ]
    if not text.startswith("[") or not text.endswith("]"):
        match = re.search(r'\[.*\]', text, re.DOTALL)
        if match:
            text = match.group(0)

    try:
        items = json.loads(text)
    except Exception as e:
        print("❌ JSON Parse Error:", e)
        print("ข้อความที่ Parse ไม่ผ่าน (300 ตัวแรก):", text[:300])
        return {"success": False, "error": "AI ตอบผิดรูปแบบ ไม่ใช่ JSON ที่ถูกต้อง"}

    if isinstance(items, dict):
        items = items.get("questions", items)

    if not isinstance(items, list):
        return {"success": False, "error": "AI ตอบผิดรูปแบบ (ไม่ใช่ List)"}

    # =====================================================
    # 6) ตรวจสอบข้อมูล (ผ่อนปรน ถ้า AI ไม่ส่งรูปมาก็ยอมให้เป็นข้อความ)
    # =====================================================
    img_by_ref = dict(images)
    saved_img = {}

    def save_ref(ref):
        if ref not in saved_img:
            os.makedirs(QUIZ_UPLOAD_DIR, exist_ok=True)
            fname = uuid.uuid4().hex + ".jpg"
            with open(os.path.join(QUIZ_UPLOAD_DIR, fname), "wb") as f:
                f.write(img_by_ref[ref])
            saved_img[ref] = fname
        return saved_img[ref]

    questions = []
    for q in items:
        if not isinstance(q, dict) or not q.get("question"):
            continue
            
        # แปลง answer เป็น int เผื่อ AI ส่งมาเป็น String (เช่น "0" หรือ "1")
        answer = q.get("answer")
        if isinstance(answer, str) and answer.isdigit():
            answer = int(answer)

        base = {
            "question": q["question"],
            "explanation": q.get("explanation", ""),
            "explanation_wrong": q.get("explanation_wrong", ""),
        }

        # แบบ B: ตัวเลือกเป็นรูป
        refs_b = q.get("choice_images")
        if image_mode and isinstance(refs_b, list) and refs_b:
            ok = (
                2 <= len(refs_b) <= 4
                and all(isinstance(r, str) and r in img_by_ref for r in refs_b)
                and len(set(refs_b)) == len(refs_b)
                and isinstance(answer, int)
                and 0 <= answer < len(refs_b)
            )
            if ok:
                questions.append({
                    **base,
                    "choice_type": "image",
                    "choices": [save_ref(r) for r in refs_b],
                    "answer": answer,
                    "image_file": None,
                })
            continue

        # แบบ A และโหมดข้อความ
        choices = q.get("choices")
        if not isinstance(choices, list):
            continue
            
        # แปลง choices เป็น string ทั้งหมด เผื่อ AI ส่งมาเป็นตัวเลข
        choices = [str(c).strip() for c in choices]

        if not (2 <= len(choices) <= 4) or not all(choices):
            continue
        if not isinstance(answer, int) or not (0 <= answer < len(choices)):
            continue

        image_file = None
        if image_mode:
            ref = q.get("image_ref")
            # 👇 ถ้า AI หา ref ไม่เจอ ให้ยอมรับเป็นข้อความล้วนแทน ไม่ต้องตัดทิ้ง
            if isinstance(ref, str) and ref in img_by_ref:
                image_file = save_ref(ref)

        questions.append({
            **base,
            "choice_type": "text",
            "choices": choices,
            "answer": answer,
            "image_file": image_file,
        })

    print(f"[quiz-ai] โหมด {choice_type} | เริ่มหน้า {start_page} | ถอดข้อความ+เตรียมภาพ {t1 - t0:.1f}s | "
          f"AI {t2 - t1:.1f}s | รวม {time.time() - t0:.1f}s | ภาพแนบ {len(images)} | "
          f"ได้ {len(questions)} ข้อ")

    if len(questions) == 0:
        return {"success": False, "error": "AI สร้างข้อสอบไม่สำเร็จ หรือรูปแบบ JSON ผิดพลาดทั้งหมด"}

    return {
        "success": True,
        "choice_type": choice_type,
        "files": [os.path.basename(n).split("_", 1)[-1] for n in names],
        "questions": questions,
    }

    # 2) ถอดข้อความ (เริ่มจากหน้า start_page ตัดตามงบตัวอักษร) + ครอปรูปเฉพาะหน้าที่ส่งข้อความไป
    doc_text = ""
    images = []  # (อ้างอิง "ไฟล์:หน้า" หรือ "ไฟล์:หน้า.ลำดับรูป", jpeg bytes)
    budget = MAX_DOC_CHARS // len(names)
    try:
        for k, name in enumerate(names, start=1):
            text, last_page = trim_pages(get_doc_text(name), budget, start_page)
            doc_text += f"\n\n# ไฟล์ {k}: {name}\n" + text
            if with_images and len(images) < MAX_IMAGES:
                pdf_path = os.path.join(TRAIN_DIR, os.path.basename(name))
                for page_no, idx, img in render_image_pages(
                    pdf_path, MAX_IMAGES - len(images), start_page, last_page
                ):
                    ref = f"{k}:{page_no}" if idx == 0 else f"{k}:{page_no}.{idx + 1}"
                    images.append((ref, img))
    except Exception as e:
        return {"success": False, "error": f"อ่านเอกสารไม่สำเร็จ: {str(e)}"}
    t1 = time.time()

    if image_mode and not images:
        return {
            "success": False,
            "error": f"ไม่พบรูปภาพในเอกสารช่วงที่อ่าน (เริ่มหน้า {start_page}) "
                     "ลองเปลี่ยนเอกสาร หรือเลือกตัวเลือกแบบข้อความ",
        }

    # 3) สร้าง prompt
    if not image_mode:
        prompt = (
            f"คุณเป็นอาจารย์สอนภาษา C ออกข้อสอบปรนัยจำนวน {count} ข้อ จากเนื้อหาในเอกสารด้านล่างเท่านั้น\n"
            "ตอบเป็นภาษาไทย ตัวเลือก 4 ข้อ (ข้อจริง/เท็จใช้ 2 ตัวเลือกได้) มีคำตอบถูกเพียงข้อเดียว\n"
            "ไม่มีภาพแนบ ห้ามออกข้อที่ต้องดูรูป\n"
            "ตอบเป็น JSON array เท่านั้น แต่ละข้อมีฟิลด์:\n"
            '  "question": โจทย์,\n'
            '  "choices": [ตัวเลือก...],\n'
            '  "answer": ลำดับตัวเลือกที่ถูก เริ่มที่ 0,\n'
            '  "explanation": อธิบายว่าทำไมข้อที่ถูกจึงถูก (สั้น 1-2 ประโยค),\n'
            '  "explanation_wrong": อธิบายว่าข้อที่ผิดผิดเพราะอะไร (สั้น 1-2 ประโยค)\n'
        )
    else:
        refs = ", ".join(ref for ref, _ in images)
        prompt = (
            f"คุณเป็นอาจารย์สอนภาษา C ออกข้อสอบปรนัยจำนวน {count} ข้อ จากเนื้อหาในเอกสารด้านล่างเท่านั้น\n"
            "ตอบเป็นภาษาไทย มีคำตอบถูกเพียงข้อเดียว\n"
            f"มีภาพจากเอกสารแนบมา (อ้างอิง: {refs} รูปแบบ ไฟล์:หน้า หรือ ไฟล์:หน้า.ลำดับรูป)\n"
            "ทุกข้อต้องใช้ภาพ โดยออกผสมกัน 2 แบบ ประมาณครึ่งต่อครึ่ง:\n"
            '  แบบ A (โจทย์มีรูปประกอบ): ใส่ "image_ref" เป็นอ้างอิงของภาพ เขียนโจทย์ให้อ้างถึง "ภาพที่แนบ" '
            '"choices" เป็นข้อความ 4 ข้อ และ "choice_images" เป็น null\n'
            '  แบบ B (ตัวเลือกเป็นรูป): ถามให้เลือกภาพที่ตรงกับคำอธิบาย (เช่น "ภาพใดแสดง ...") '
            'ใส่ "choice_images" เป็นอ้างอิงของภาพ 2-4 ภาพที่ต่างกัน (ภาพที่ถูกต้องรวมอยู่ด้วย) '
            '"choices" เป็น [] และ "image_ref" เป็น null\n'
            "ในแบบ B ห้ามใช้ภาพเดียวกันซ้ำในข้อเดียวกัน ถ้ามีภาพแนบน้อยกว่า 2 ภาพ ห้ามออกแบบ B\n"
            "ภาพเดียวกันใช้ซ้ำข้ามข้อได้ แต่ต้องถามคนละประเด็น\n"
            "ตอบเป็น JSON array เท่านั้น แต่ละข้อมีฟิลด์:\n"
            '  "question": โจทย์,\n'
            '  "choices": [ตัวเลือกข้อความ...] (แบบ B ให้เป็น []),\n'
            '  "answer": ลำดับตัวเลือกที่ถูก เริ่มที่ 0 (แบบ B นับตามลำดับใน choice_images),\n'
            '  "explanation": อธิบายว่าทำไมข้อที่ถูกจึงถูก (สั้น 1-2 ประโยค),\n'
            '  "explanation_wrong": อธิบายว่าข้อที่ผิดผิดเพราะอะไร (สั้น 1-2 ประโยค),\n'
            '  "image_ref": อ้างอิงภาพ (แบบ A) หรือ null,\n'
            '  "choice_images": [อ้างอิงภาพ...] (แบบ B) หรือ null\n'
        )
    prompt += f"\n===== เอกสาร =====\n{doc_text}"

    # 4) เรียก Gemini
    text, err = call_gemini_quiz(prompt, images)
    t2 = time.time()
    if not text:
        return {"success": False, "error": f"AI ไม่ตอบกลับ ({err})"}

    # 5) แกะ JSON และตรวจแต่ละข้อ
    text = text.replace("```json", "").replace("```", "").strip()
    try:
        items = json.loads(text)
    except Exception as e:
        print("JSON parse error:", e)
        return {"success": False, "error": "AI ตอบผิดรูปแบบ ลองใหม่อีกครั้ง"}

    # รองรับ {"questions":[...]} หรือ key อื่นที่เป็น list
    if isinstance(items, dict):
        lst = items.get("questions")
        if not isinstance(lst, list):
            lst = next((v for v in items.values() if isinstance(v, list)), None)
        # โมเดลเล็กอาจตอบข้อเดียวเป็น object
        if lst is None and "question" in items:
            lst = [items]
        items = lst
    if not isinstance(items, list):
        print("โครงสร้างไม่ใช่ list:", type(items))
        return {"success": False, "error": "AI ตอบผิดรูปแบบ ลองใหม่อีกครั้ง"}

    img_by_ref = dict(images)
    saved_img = {}  # อ้างอิงภาพ -> ชื่อไฟล์ที่เซฟแล้ว (ใช้ภาพเดียวกันไม่เซฟซ้ำ)

    def save_ref(ref):
        if ref not in saved_img:
            os.makedirs(QUIZ_UPLOAD_DIR, exist_ok=True)
            fname = uuid.uuid4().hex + ".jpg"
            with open(os.path.join(QUIZ_UPLOAD_DIR, fname), "wb") as f:
                f.write(img_by_ref[ref])
            saved_img[ref] = fname
        return saved_img[ref]

    questions = []
    for q in items:
        if not isinstance(q, dict) or not q.get("question"):
            continue
        answer = q.get("answer")
        base = {
            "question": q["question"],
            "explanation": q.get("explanation", ""),
            "explanation_wrong": q.get("explanation_wrong", ""),
        }

        # แบบ B: ตัวเลือกเป็นรูป (เฉพาะโหมดรูปภาพ)
        refs_b = q.get("choice_images")
        if image_mode and isinstance(refs_b, list) and refs_b:
            ok = (
                2 <= len(refs_b) <= 4
                and all(isinstance(r, str) and r in img_by_ref for r in refs_b)
                and len(set(refs_b)) == len(refs_b)
                and isinstance(answer, int)
                and 0 <= answer < len(refs_b)
            )
            if ok:
                questions.append({
                    **base,
                    "choice_type": "image",
                    "choices": [save_ref(r) for r in refs_b],
                    "answer": answer,
                    "image_file": None,
                })
            continue

        # แบบ A และโหมดข้อความ: ตัวเลือกเป็นข้อความ
        choices = q.get("choices")
        if not isinstance(choices, list):
            continue
        if not (2 <= len(choices) <= 4) or not all(isinstance(x, str) and x.strip() for x in choices):
            continue
        if not isinstance(answer, int) or not (0 <= answer < len(choices)):
            continue

        image_file = None
        if image_mode:
            ref = q.get("image_ref")
            if not (isinstance(ref, str) and ref in img_by_ref):
                continue  # โหมดรูปภาพ: ทุกข้อต้องใช้รูป
            image_file = save_ref(ref)

        questions.append({
            **base,
            "choice_type": "text",
            "choices": choices,
            "answer": answer,
            "image_file": image_file,
        })

    print(f"[quiz-ai] โหมด {choice_type} | เริ่มหน้า {start_page} | ถอดข้อความ+เตรียมภาพ {t1 - t0:.1f}s | "
          f"Gemini {t2 - t1:.1f}s | รวม {time.time() - t0:.1f}s | ภาพแนบ {len(images)} | "
          f"ได้ {len(questions)} ข้อ")

    return {
        "success": True,
        "choice_type": choice_type,
        "files": [os.path.basename(n).split("_", 1)[-1] for n in names],
        "questions": questions,
    }

    # 2) ถอดข้อความ (ตัดตามงบตัวอักษร) + เตรียมภาพเฉพาะหน้าที่ส่งข้อความไป
    doc_text = ""
    images = []  # (อ้างอิง "ไฟล์:หน้า", jpeg bytes)
    budget = MAX_DOC_CHARS // len(names)
    try:
        for k, name in enumerate(names, start=1):
            text, last_page = trim_pages(get_doc_text(name), budget)
            doc_text += f"\n\n# ไฟล์ {k}: {name}\n" + text
            if with_images and len(images) < MAX_IMAGES:
                pdf_path = os.path.join(TRAIN_DIR, os.path.basename(name))
                for page_no, img in render_image_pages(pdf_path, MAX_IMAGES - len(images), last_page):
                    images.append((f"{k}:{page_no}", img))
    except Exception as e:
        return {"success": False, "error": f"อ่านเอกสารไม่สำเร็จ: {str(e)}"}
    t1 = time.time()

    # 3) สร้าง prompt (ให้คำอธิบายสั้น เพื่อให้ AI สร้างเสร็จเร็ว)
    prompt = (
        f"คุณเป็นอาจารย์สอนภาษา C ออกข้อสอบปรนัยจำนวน {count} ข้อ จากเนื้อหาในเอกสารด้านล่างเท่านั้น\n"
        "ตอบเป็นภาษาไทย ตัวเลือก 4 ข้อ (ข้อจริง/เท็จใช้ 2 ตัวเลือกได้) มีคำตอบถูกเพียงข้อเดียว\n"
        "ตอบเป็น JSON array เท่านั้น แต่ละข้อมีฟิลด์:\n"
        '  "question": โจทย์,\n'
        '  "choices": [ตัวเลือก...],\n'
        '  "answer": ลำดับตัวเลือกที่ถูก เริ่มที่ 0,\n'
        '  "explanation": อธิบายว่าทำไมข้อที่ถูกจึงถูก (สั้น 1-2 ประโยค),\n'
        '  "explanation_wrong": อธิบายว่าข้อที่ผิดผิดเพราะอะไร (สั้น 1-2 ประโยค),\n'
        '  "image_ref": ดูกฎด้านล่าง\n'
    )
    if images:
        refs = ", ".join(ref for ref, _ in images)
        prompt += (
            f"\nมีภาพของบางหน้าแนบมา (อ้างอิง: {refs} รูปแบบ ไฟล์:หน้า)\n"
            "ถ้าโจทย์ข้อไหนต้องดูภาพประกอบ (เช่น ผังงาน) ให้ใส่ image_ref เป็นอ้างอิงของภาพนั้น "
            'และเขียนโจทย์ให้อ้างถึง "ภาพที่แนบ" ส่วนข้อที่ไม่ต้องดูภาพให้ใส่ null\n'
        )
    else:
        prompt += '\nไม่มีภาพแนบ ห้ามออกข้อที่ต้องดูรูป และให้ใส่ image_ref เป็น null ทุกข้อ\n'
    prompt += f"\n===== เอกสาร =====\n{doc_text}"

    # 4) เรียก Gemini
    text, err = call_gemini_quiz(prompt, images)
    t2 = time.time()
    if not text:
        return {"success": False, "error": f"AI ไม่ตอบกลับ ({err})"}

    # 5) แกะ JSON และตรวจแต่ละข้อ
    text = text.replace("```json", "").replace("```", "").strip()
    try:
        items = json.loads(text)
    except Exception:
        return {"success": False, "error": "AI ตอบผิดรูปแบบ ลองใหม่อีกครั้ง"}
    if isinstance(items, dict):
        items = items.get("questions")
    if not isinstance(items, list):
        return {"success": False, "error": "AI ตอบผิดรูปแบบ ลองใหม่อีกครั้ง"}

    img_by_ref = dict(images)
    saved_img = {}  # อ้างอิงภาพ -> ชื่อไฟล์ที่เซฟแล้ว (ข้อที่ใช้ภาพเดียวกันไม่เซฟซ้ำ)
    questions = []
    for q in items:
        if not isinstance(q, dict):
            continue
        choices = q.get("choices")
        answer = q.get("answer")
        if not q.get("question") or not isinstance(choices, list):
            continue
        if not (2 <= len(choices) <= 4) or not all(isinstance(x, str) and x.strip() for x in choices):
            continue
        if not isinstance(answer, int) or not (0 <= answer < len(choices)):
            continue

        # ถ้าข้อนี้อ้างภาพ -> เซฟ JPEG ลงโฟลเดอร์ quiz
        image_file = None
        ref = q.get("image_ref")
        if isinstance(ref, str) and ref in img_by_ref:
            if ref not in saved_img:
                os.makedirs(QUIZ_UPLOAD_DIR, exist_ok=True)
                name = uuid.uuid4().hex + ".jpg"
                with open(os.path.join(QUIZ_UPLOAD_DIR, name), "wb") as f:
                    f.write(img_by_ref[ref])
                saved_img[ref] = name
            image_file = saved_img[ref]

        questions.append({
            "question": q["question"],
            "choices": choices,
            "answer": answer,
            "explanation": q.get("explanation", ""),
            "explanation_wrong": q.get("explanation_wrong", ""),
            "image_file": image_file,
        })

    print(f"[quiz-ai] ถอดข้อความ+เตรียมภาพ {t1 - t0:.1f}s | Gemini {t2 - t1:.1f}s | "
          f"รวม {time.time() - t0:.1f}s | ภาพแนบ {len(images)} | ได้ {len(questions)} ข้อ")

    return {
        "success": True,
        "files": [os.path.basename(n).split("_", 1)[-1] for n in names],
        "questions": questions,
    }

@app.get("/admin/chapters")
def list_chapters():
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT ch.id, ch.chapter_no, ch.title,
                       s.section_id, s.name AS section_name,
                       g.term
                FROM chapters ch
                JOIN sections s ON s.section_id = ch.section_id
                JOIN class_groups g ON g.id = s.class_group_id
                ORDER BY g.term, s.sort_order, ch.chapter_no
                """
            )
            rows = c.fetchall()
        return {"success": True, "data": rows}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.get("/admin/term-summary")
def term_summary():
    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                  t.id_term,
                  t.term,
                  TRIM(SUBSTRING_INDEX(t.term,'/',-1)) AS year,
                  SUBSTRING_INDEX(TRIM(SUBSTRING_INDEX(t.term,'/',1)),' ',-1) AS sem,
                  m.day_sob AS midterm_date, m.start_sob_time AS midterm_start, m.end_sob_time AS midterm_end,
                  f.day_sob AS final_date,   f.start_sob_time AS final_start,   f.end_sob_time AS final_end,
                  (SELECT COUNT(*) FROM class_groups c WHERE c.term = t.term) AS group_count
                FROM term t
                LEFT JOIN term m ON TRIM(SUBSTRING_INDEX(m.term,'/',-1)) = TRIM(SUBSTRING_INDEX(t.term,'/',-1))
                                AND SUBSTRING_INDEX(TRIM(SUBSTRING_INDEX(m.term,'/',1)),' ',-1) = '1'
                LEFT JOIN term f ON TRIM(SUBSTRING_INDEX(f.term,'/',-1)) = TRIM(SUBSTRING_INDEX(t.term,'/',-1))
                                AND SUBSTRING_INDEX(TRIM(SUBSTRING_INDEX(f.term,'/',1)),' ',-1) = '2'
                ORDER BY year DESC, sem DESC
            """)
            rows = cur.fetchall()
        return {"success": True, "data": [
            {k: (str(v) if v is not None and k not in ("group_count", "id_term") else v) for k, v in r.items()}
            for r in rows
        ]}
    finally:
        conn.close()

@app.post("/auth/profile")
def update_profile(body: ProfileIn):
    id_student = body.id_student.strip()
    full_name = f"{body.name.strip()} {body.surname.strip()}".strip()
    if not id_student or not body.name.strip() or not body.surname.strip():
        return {"success": False, "error": "กรุณากรอกข้อมูลให้ครบ"}

    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            # รหัสนักศึกษาห้ามซ้ำกับคนอื่น
            cur.execute(
                "SELECT user_id FROM users WHERE id_student = %s AND user_id <> %s",
                (id_student, body.user_id),
            )
            if cur.fetchone():
                return {"success": False, "error": "รหัสนักศึกษานี้ถูกใช้แล้ว"}

            cur.execute(
                "UPDATE users SET id_student = %s, name = %s WHERE user_id = %s",
                (id_student, full_name, body.user_id),
            )
            if cur.rowcount == 0:
                return {"success": False, "error": "ไม่พบผู้ใช้"}
        conn.commit()
        return {"success": True, "id_student": id_student, "name": full_name}
    finally:
        conn.close()

@app.post("/admin/term-create")
def create_term(body: TermIn):
    if body.semester not in (1, 2):
        return {"success": False, "error": "เทอมต้องเป็น 1 หรือ 2"}
    if not (2500 <= body.year <= 2700):
        return {"success": False, "error": "ปีการศึกษาไม่ถูกต้อง"}
    if body.start_time >= body.end_time:
        return {"success": False, "error": "เวลาเริ่มต้องน้อยกว่าเวลาสิ้นสุด"}

    # รูปแบบต้องตรงกับข้อมูลเดิม: "เทอมที่ 1 / 2569"
    term_name = f"เทอมที่ {body.semester} / {body.year}"

    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id_term FROM term WHERE term = %s", (term_name,))
            if cur.fetchone():
                return {"success": False, "error": f"{term_name} มีอยู่แล้ว"}
            cur.execute(
                """INSERT INTO term (term, day_sob, start_sob_time, end_sob_time, section)
                   VALUES (%s, %s, %s, %s, %s)""",
                (term_name, body.day_sob, body.start_time, body.end_time, body.semester),
            )
            new_term_id = cur.lastrowid
            cur.execute(
                """INSERT INTO sections (class_group_id, name, day_sob, start_sob_time, end_sob_time, sort_order, id_term)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (None, "กลางภาค" if body.semester == 1 else "ปลายภาค",
                 body.day_sob, body.start_time, body.end_time, body.semester, new_term_id),
            )
        conn.commit()
        return {"success": True, "term": term_name}
    finally:
        conn.close()

@app.get("/admin/term-chapters")
def term_chapters(id_term: int):
    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.section_id, s.name, s.sort_order, s.id_term, t.term
                FROM sections s
                JOIN term t ON t.id_term = s.id_term
                WHERE s.id_term = %s
                ORDER BY s.sort_order
            """, (id_term,))
            sections = cur.fetchall()
        return {"success": True, "data": sections}
    finally:
        conn.close()


class ChapterIn(BaseModel):
    section_id: int
    title: str

@app.post("/admin/chapter-create")
def chapter_create(body: ChapterIn):
    title = body.title.strip()
    if not title:
        return {"success": False, "error": "กรุณากรอกชื่อบท"}
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(chapter_no),0)+1 AS n FROM chapters WHERE section_id=%s", (body.section_id,))
            n = cur.fetchone()["n"]
            cur.execute(
                "INSERT INTO chapters (section_id, chapter_no, title) VALUES (%s,%s,%s)",
                (body.section_id, n, title),
            )
        conn.commit()
        return {"success": True, "chapter_no": n}
    finally:
        conn.close()

@app.delete("/admin/chapter-delete/{chapter_id}")
def chapter_delete(chapter_id: int):
    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM quiz_questions WHERE chapter_id=%s", (chapter_id,))
            if cur.fetchone()["n"] > 0:
                return {"success": False, "error": "บทนี้มีข้อสอบอยู่ ลบไม่ได้"}
            cur.execute("DELETE FROM chapters WHERE id=%s", (chapter_id,))
        conn.commit()
        return {"success": True}
    finally:
        conn.close()

import os, re

SLIDE_DIR = "uploads/slides"
TRAIN_DIR = "uploads/trainAI"

@app.get("/admin/documents")
def list_documents():
    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id_file, filename, created_at FROM trainpdf")
            train = cur.fetchall()
            cur.execute("SELECT slide_id, title, file_name, created_at FROM slides WHERE file_name IS NOT NULL AND file_name <> ''")
            slides = cur.fetchall()

        def size_of(folder, fn):
            p = os.path.join(folder, fn)
            return os.path.getsize(p) if os.path.isfile(p) else None

        data = []
        for r in train:
            fn = r["filename"]
            data.append({
                "key": f"train-{r['id_file']}",
                "source": "train",
                "id": r["id_file"],
                "display_name": re.sub(r"^[0-9a-f]{8}_", "", fn),  # ตัด prefix สุ่ม 8 ตัว
                "size": size_of(TRAIN_DIR, fn),
                "url": f"/uploads/trainAI/{fn}",
                "created_at": str(r["created_at"]),
            })
        for r in slides:
            fn = r["file_name"]
            data.append({
                "key": f"slide-{r['slide_id']}",
                "source": "slide",
                "id": r["slide_id"],
                "display_name": r["title"] or fn,
                "size": size_of(SLIDE_DIR, fn),
                "url": f"/uploads/slides/{fn}",
                "created_at": str(r["created_at"]),
            })
        data.sort(key=lambda x: x["created_at"], reverse=True)
        return {"success": True, "data": data}
    finally:
        conn.close()


@app.delete("/admin/documents/{source}/{doc_id}")
def delete_document(source: str, doc_id: int):
    if source not in ("train", "slide"):
        return {"success": False, "error": "ประเภทไม่ถูกต้อง"}
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            if source == "train":
                cur.execute("SELECT filename AS fn FROM trainpdf WHERE id_file=%s", (doc_id,))
                folder, table, key = TRAIN_DIR, "trainpdf", "id_file"
            else:
                cur.execute("SELECT file_name AS fn FROM slides WHERE slide_id=%s", (doc_id,))
                folder, table, key = SLIDE_DIR, "slides", "slide_id"
            row = cur.fetchone()
            if not row:
                return {"success": False, "error": "ไม่พบเอกสาร"}
            cur.execute(f"DELETE FROM {table} WHERE {key}=%s", (doc_id,))
        conn.commit()
        path = os.path.join(folder, row["fn"])
        if os.path.isfile(path):
            os.remove(path)
        return {"success": True}
    finally:
        conn.close()

from pydantic import BaseModel
from typing import Dict

LETTERS = ["a", "b", "c", "d"]

@app.get("/quiz/chapter/{chapter_id}")
def quiz_by_chapter(chapter_id: int):
    conn = get_conn()  # <- เปลี่ยนให้ตรงกับของจริง
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT question_id, question, choice_type, image_file,
                       choice_a, choice_b, choice_c, choice_d
                FROM quiz_questions
                WHERE chapter_id = %s AND status = 'published'
                ORDER BY question_id
            """, (chapter_id,))
            rows = cur.fetchall()
        data = []
        for r in rows:
            choices = [
                {"key": k, "value": r[f"choice_{k}"]}
                for k in LETTERS
                if r.get(f"choice_{k}") not in (None, "")
            ]
            data.append({
                "question_id": r["question_id"],
                "question": r["question"],
                "choice_type": r["choice_type"] or "text",
                "image_file": r["image_file"],
                "choices": choices,
            })
        return {"success": True, "data": data}
    finally:
        conn.close()


class QuizSubmit(BaseModel):
    answers: Dict[str, str]  # question_id -> "a".."d"

class QuizSubmit(BaseModel):
    user_id: int  # 👈 เพิ่มบรรทัดนี้ (Frontend ต้องส่ง user_id มาด้วย)
    answers: Dict[str, str]

@app.post("/quiz/chapter/{chapter_id}/submit")
def quiz_submit(chapter_id: int, body: QuizSubmit):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT question_id, correct_choice, explanation, explanation_wrong
                FROM quiz_questions
                WHERE chapter_id = %s AND status = 'published'
                ORDER BY question_id
            """, (chapter_id,))
            rows = cur.fetchall()
            
            items, score = [], 0
            for r in rows:
                correct = (r["correct_choice"] or "").strip().lower()
                chosen = (body.answers.get(str(r["question_id"])) or "").strip().lower()
                ok = chosen != "" and chosen == correct
                score += 1 if ok else 0
                items.append({
                    "question_id": r["question_id"],
                    "chosen": chosen,
                    "correct": correct,
                    "is_correct": ok,
                    "explanation": r["explanation"],
                    "explanation_wrong": r["explanation_wrong"],
                })
                
            # 👇 ย้าย INSERT เข้ามาไว้ใน with block เดียวกัน
            if len(rows) > 0:
                cur.execute("""
                    INSERT INTO quiz_submissions (user_id, chapter_id, score, total)
                    VALUES (%s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE 
                        score = VALUES(score), 
                        total = VALUES(total), 
                        submitted_at = NOW()
                """, (body.user_id, chapter_id, score, len(rows)))
            
            conn.commit() # ย้าย commit เข้ามาใน with ด้วย

        return {"success": True, "score": score, "total": len(rows), "items": items}
    finally:
        conn.close()

@app.post("/labs/submit")
def lab_submit(body: LabSubmitIn):
    if not body.code.strip():
        return {"success": False, "error": "ยังไม่มีโค้ด"}
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT 1 FROM lab WHERE id_lab=%s", (body.id_lab,))
            if not c.fetchone():
                return {"success": False, "error": "ไม่พบโจทย์ข้อนี้"}
            c.execute(
                "SELECT submitted_at FROM lab_submissions WHERE id_lab=%s AND user_id=%s",
                (body.id_lab, body.user_id),
            )
            if c.fetchone():
                return {"success": False, "error": "ส่ง Lab ข้อนี้ไปแล้ว", "already": True}
            c.execute(
                "INSERT INTO lab_submissions (id_lab, user_id, code, output) VALUES (%s,%s,%s,%s)",
                (body.id_lab, body.user_id, body.code, body.output[:5000]),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


@app.get("/labs/{id_lab}/submission/{user_id}")
def lab_submission_status(id_lab: int, user_id: int):
    """นักเรียนคนนี้ส่งข้อนี้แล้วหรือยัง + ผลตรวจจากอาจารย์"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT s.code, s.submitted_at, r.score, r.comment
                FROM lab_submissions s
                LEFT JOIN lab_reviews r ON r.submission_id = s.id
                WHERE s.id_lab = %s AND s.user_id = %s
                ORDER BY s.id DESC
                LIMIT 1
                """,
                (id_lab, user_id),
            )
            row = c.fetchone()
        if not row:
            return {"success": True, "submitted": False}
        return {
            "success": True,
            "submitted": True,
            "code": row["code"],
            "submitted_at": str(row["submitted_at"]),
            "score": float(row["score"]) if row["score"] is not None else None,
            "comment": row["comment"],
        }
    finally:
        conn.close()


@app.get("/labs/{id_lab}/submissions")
def lab_submissions(id_lab: int):
    """ฝั่งอาจารย์: ใครส่ง lab นี้แล้วบ้าง"""
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """SELECT u.user_id, u.name, u.id_student, s.submitted_at
                   FROM lab_submissions s JOIN users u ON u.user_id = s.user_id
                   WHERE s.id_lab = %s ORDER BY s.submitted_at""",
                (id_lab,),
            )
            return {"success": True, "data": [
                {**r, "submitted_at": str(r["submitted_at"])} for r in c.fetchall()
            ]}
    finally:
        conn.close()

@app.get("/labs/history/{user_id}")
def lab_history(user_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT l.id_lab, l.namelab, l.detail,
                       ch.id AS chapter_id, ch.chapter_no, ch.title AS chapter_title,
                       s.submitted_at
                FROM lab l
                JOIN chapters ch ON ch.id = l.labchapter
                LEFT JOIN lab_submissions s
                       ON s.id_lab = l.id_lab AND s.user_id = %s
                ORDER BY ch.id, l.id_lab
                """,
                (user_id,),
            )
            rows = c.fetchall()
        return {"success": True, "data": [
            {**r, "submitted_at": str(r["submitted_at"]) if r["submitted_at"] else None}
            for r in rows
        ]}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
@app.get("/teacher/my-classes")
def teacher_my_classes(email: str):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # 1. หา user จากอีเมล ต้องเป็นอาจารย์ (role = 1)
            cur.execute(
                "SELECT user_id FROM users WHERE email = %s AND role = '1'",
                (email,),
            )
            t = cur.fetchone()
            if not t:
                raise HTTPException(status_code=403, detail="ไม่พบบัญชีอาจารย์ผู้สอน")

            uid = t["user_id"]

            # 2. ดึงข้อมูลห้องเรียน (เพิ่ม cg.join_code)
            cur.execute(
                """
                SELECT cg.id, cg.group_name, cg.term, cg.course_title, cg.join_code,
                       COALESCE(NULLIF(cg.teacher_assist, ''), u_assistant.name, cg.teacher_name, '') AS teacher_assist,
                       COALESCE(NULLIF(cg.teacher_assist, ''), u_assistant.name, cg.teacher_name, '') AS teacher_name,
                       COALESCE(NULLIF(cg.teacher_assist, ''), u_assistant.name, cg.teacher_name, '') AS teacher,
                       COALESCE(NULLIF(cg.teacher_assist, ''), u_assistant.name, '') AS assistant_name,
                       (SELECT COUNT(*) FROM enrollments e
                         WHERE e.class_group_id = cg.id) AS student_count,
                       (SELECT COUNT(DISTINCT ls.user_id)
                          FROM lab_submissions ls
                          JOIN enrollments e2 ON e2.user_id = ls.user_id
                         WHERE e2.class_group_id = cg.id) AS submitted_count
                FROM class_groups cg
                LEFT JOIN users u_assistant ON cg.assistant_id = u_assistant.user_id
                WHERE cg.teacher_id = %s OR cg.assistant_id = %s
                ORDER BY cg.term, cg.group_name
                """,
                (uid, uid),
            )
            classes = cur.fetchall()

            # 3. วนลูปดึงข้อมูลใบงานและสถานะของแต่ละห้อง
            for cls in classes:
                class_id = cls["id"]
                cur.execute(
                    """
                    SELECT 
                        l.namelab AS lab_name,
                        COUNT(DISTINCT CASE WHEN e.user_id IS NOT NULL AND lr.id IS NULL THEN ls.user_id END) AS pending,
                        COUNT(DISTINCT CASE WHEN e.user_id IS NOT NULL AND lr.id IS NOT NULL THEN ls.user_id END) AS graded
                    FROM lab l
                    JOIN chapters ch ON CAST(l.lab_ofchapter AS UNSIGNED) = ch.id
                    JOIN sections sec ON ch.section_id = sec.section_id
                    LEFT JOIN lab_submissions ls ON ls.id_lab = l.id_lab
                    LEFT JOIN enrollments e ON e.user_id = ls.user_id AND e.class_group_id = sec.class_group_id
                    LEFT JOIN lab_reviews lr ON lr.submission_id = ls.id
                    WHERE sec.class_group_id = %s
                    GROUP BY l.id_lab, l.namelab
                    ORDER BY l.id_lab ASC
                    """,
                    (class_id,)
                )
                cls["labs"] = cur.fetchall()

            return {"success": True, "data": classes}
    finally:
        conn.close()

@app.get("/teacher/class/{class_id}/students")
def teacher_class_students(class_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, group_name, term, course_title, join_code FROM class_groups WHERE id = %s",
                (class_id,),
            )
            cls = cur.fetchone()
            if not cls:
                return {"success": False, "error": "ไม่พบห้องเรียน"}

            cur.execute(
                """
                SELECT u.user_id, u.id_student, u.name, u.email, u.picture, e.joined_at
                FROM enrollments e
                JOIN users u ON u.user_id = e.user_id
                WHERE e.class_group_id = %s
                ORDER BY e.joined_at
                """,
                (class_id,),
            )
            rows = cur.fetchall()

        students = []
        verified = 0
        for r in rows:
            # สมมติ: ถือว่า Verified เมื่อนักเรียนกรอกรหัสนักศึกษาแล้ว (users.id_student ไม่ว่าง)
            is_verified = bool(r["id_student"])
            if is_verified:
                verified += 1
            students.append({
                "user_id": r["user_id"],
                "id_student": r["id_student"] or "",
                "name": r["name"] or "",
                "email": r["email"],
                "picture": r["picture"] or "",
                "status": "Verified" if is_verified else "Pending",
                "joined_at": str(r["joined_at"]),
            })

        return {
            "success": True,
            "class": cls,
            "total": len(students),
            "verified": verified,
            "pending": len(students) - verified,
            "students": students,
        }
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()


class JoinCodeBody(BaseModel):
    join_code: str

@app.put("/teacher/class/{class_id}/join-code")
def update_join_code(class_id: int, body: JoinCodeBody):
    code = body.join_code.strip()

    # ต้องเป็นตัวเลข 4 หลักเท่านั้น
    if not re.fullmatch(r"\d{4}", code):
        return {"success": False, "error": "รหัสต้องเป็นตัวเลข 4 หลัก"}

    conn = get_conn()  # ใช้ตัวเดียวกับที่โปรเจกต์ใช้จริง
    try:
        cur = conn.cursor()

        # เช็กว่ามีกลุ่มเรียนนี้จริง
        cur.execute("SELECT id FROM class_groups WHERE id = %s", (class_id,))
        if not cur.fetchone():
            return {"success": False, "error": "ไม่พบกลุ่มเรียน"}

        # กันรหัสซ้ำกับห้องอื่น
        cur.execute(
            "SELECT id FROM class_groups WHERE join_code = %s AND id <> %s",
            (code, class_id),
        )
        if cur.fetchone():
            return {"success": False, "error": "รหัสนี้ถูกใช้แล้ว กรุณาสุ่มใหม่"}

        cur.execute(
            "UPDATE class_groups SET join_code = %s WHERE id = %s",
            (code, class_id),
        )
        conn.commit()
        return {"success": True, "join_code": code}
    finally:
        conn.close()


class AddStudentBody(BaseModel):
    full_name: str
    id_student: str = ""
    email: str


@app.post("/teacher/class/{class_id}/students")
def add_student_to_class(class_id: int, body: AddStudentBody):
    name = body.full_name.strip()
    id_student = body.id_student.strip()
    email = body.email.strip().lower()

    if not name or not email or "@" not in email:
        return {"success": False, "error": "กรุณากรอกชื่อและอีเมลให้ถูกต้อง"}

    conn = get_conn()
    try:
        cur = conn.cursor()

        cur.execute("SELECT id FROM class_groups WHERE id = %s", (class_id,))
        if not cur.fetchone():
            return {"success": False, "error": "ไม่พบกลุ่มเรียน"}

        # ค้นหาแบบไม่สนพิมพ์เล็ก/ใหญ่ + ตัดช่องว่าง
        cur.execute(
            "SELECT user_id, role FROM users WHERE LOWER(TRIM(email)) = %s",
            (email,),
        )
        row = cur.fetchone()
        created = False

        if row:
            uid = row["user_id"] if isinstance(row, dict) else row[0]
            role = row["role"] if isinstance(row, dict) else row[1]
            if role != 0:
                return {
                    "success": False,
                    "error": "อีเมลนี้เป็นบัญชีอาจารย์/ผู้ดูแล ไม่สามารถเพิ่มเป็นนักศึกษาได้",
                }
        else:
            if id_student:
                cur.execute(
                    "SELECT user_id FROM users WHERE id_student = %s", (id_student,)
                )
                if cur.fetchone():
                    return {"success": False, "error": "รหัสนักศึกษานี้ถูกใช้แล้ว"}

            try:
                cur.execute(
                    "INSERT INTO users (google_id, email, name, id_student, role, created_at) "
                    "VALUES (NULL, %s, %s, %s, 0, NOW())",
                    (email, name, id_student or None),
                )
                uid = cur.lastrowid
                created = True
            except pymysql.err.IntegrityError as ie:
                # ถ้า INSERT ชนแม้ SELECT ไม่เจอ (เช่น case/space) → ดึงมาใช้
                conn.rollback()
                cur.execute(
                    "SELECT user_id FROM users WHERE LOWER(TRIM(email)) = %s",
                    (email,),
                )
                again = cur.fetchone()
                if not again:
                    return {
                        "success": False,
                        "error": f"เพิ่มนักศึกษาไม่สำเร็จ: {ie.args}",
                    }
                uid = again["user_id"] if isinstance(again, dict) else again[0]

        cur.execute(
            "SELECT id FROM enrollments WHERE user_id = %s AND class_group_id = %s",
            (uid, class_id),
        )
        if cur.fetchone():
            conn.rollback()
            return {"success": False, "error": "นักศึกษาคนนี้อยู่ในห้องนี้แล้ว"}

        cur.execute(
            "INSERT INTO enrollments (user_id, class_group_id, joined_at) VALUES (%s, %s, NOW())",
            (uid, class_id),
        )
        conn.commit()
        return {"success": True, "user_id": uid, "created": created}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/teacher/labs")
def list_labs():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT l.id_lab, l.labchapter, l.namelab,
                   c.id AS chapter_id,
                   s.section_id, s.name AS section_name,
                   t.id_term, t.term
            FROM lab l
            JOIN chapters c ON c.id = l.lab_ofchapter
            JOIN sections s ON s.section_id = c.section_id
            JOIN term t     ON t.id_term = s.id_term
            ORDER BY t.id_term, s.sort_order, l.labchapter, l.id_lab
        """)
        rows = cur.fetchall()
        # ถ้า cursor คืน tuple (ไม่ใช่ dict) ให้ใช้ map ด้านล่างแทน
        return {"success": True, "labs": rows}
    finally:
        conn.close()

@app.get("/teacher/labs/{id_lab}/submissions")
def lab_submissions(id_lab: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "SELECT id_lab, labchapter, namelab FROM lab WHERE id_lab = %s",
                (id_lab,),
            )
            lab = c.fetchone()
            if not lab:
                return {"success": False, "error": "ไม่พบใบงาน"}

            c.execute(
                """
                SELECT u.user_id, u.id_student, u.name, u.picture,
                       s.submitted_at
                FROM enrollments e
                JOIN users u ON u.user_id = e.user_id
                LEFT JOIN lab_submissions s
                       ON s.user_id = u.user_id
                      AND s.id = (SELECT MAX(id) FROM lab_submissions
                                  WHERE user_id = u.user_id AND id_lab = %s)
                ORDER BY u.id_student
                """,
                (id_lab,),
            )
            students = c.fetchall()
        return {"success": True, "lab": lab, "students": students}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

from pydantic import BaseModel, Field
from typing import Optional


class ReviewIn(BaseModel):
    score: Optional[float] = Field(None, ge=0, le=10)
    comment: Optional[str] = None

@app.get("/teacher/labs/{id_lab}/submissions/{user_id}")
def student_submission(id_lab: int, user_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                SELECT s.id, s.code, s.output, s.submitted_at,
                       u.name, u.id_student, u.picture,
                       r.score, r.comment
                FROM lab_submissions s
                JOIN users u ON u.user_id = s.user_id
                LEFT JOIN lab_reviews r ON r.submission_id = s.id
                WHERE s.id_lab = %s AND s.user_id = %s
                ORDER BY s.id DESC
                LIMIT 1
                """,
                (id_lab, user_id),
            )
            row = c.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบงานที่ส่ง"}
        return {"success": True, "submission": row}
    except Exception as e:
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.put("/teacher/labs/{id_lab}/submissions/{user_id}/review")
def save_review(id_lab: int, user_id: int, body: ReviewIn):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                "SELECT id FROM lab_submissions WHERE id_lab=%s AND user_id=%s "
                "ORDER BY id DESC LIMIT 1",
                (id_lab, user_id),
            )
            sub = c.fetchone()
            if not sub:
                return {"success": False, "error": "ไม่พบงานที่ส่ง"}
            c.execute(
                """
                INSERT INTO lab_reviews (submission_id, id_lab, user_id, score, comment)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE score = VALUES(score), comment = VALUES(comment)
                """,
                (sub["id"], id_lab, user_id, body.score, (body.comment or "").strip() or None),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/student/scores/{user_id}")
def get_student_scores(user_id: int, section_filter: str = "all"):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # เพิ่ม JOIN enrollments เพื่อดึงเฉพาะวิชาที่ นศ. คนนี้ลงทะเบียนไว้
            sql = """
                SELECT 
                    c.id AS chapter_id, c.chapter_no, c.title,
                    s.name AS section_name,
                    q.score AS quiz_score, q.total AS quiz_total,
                    (SELECT COALESCE(SUM(r.score), 0) FROM lab_submissions ls 
                     LEFT JOIN lab_reviews r ON r.submission_id = ls.id
                     WHERE ls.id_lab IN (SELECT id_lab FROM lab WHERE lab_ofchapter = c.id) AND ls.user_id = %s) AS lab_score,
                    (SELECT COUNT(*) * 10 FROM lab WHERE lab_ofchapter = c.id) AS lab_max_score,
                    (SELECT COUNT(DISTINCT ls.id_lab) FROM lab_submissions ls 
                     WHERE ls.id_lab IN (SELECT id_lab FROM lab WHERE lab_ofchapter = c.id) AND ls.user_id = %s) AS submitted_labs,
                    (SELECT COUNT(*) FROM lab WHERE lab_ofchapter = c.id) AS total_labs
                FROM chapters c
                JOIN sections s ON s.section_id = c.section_id
                JOIN class_groups cg ON cg.id = s.class_group_id
                JOIN enrollments e ON e.class_group_id = cg.id
                LEFT JOIN quiz_submissions q ON q.chapter_id = c.id AND q.user_id = %s
                WHERE e.user_id = %s
            """
            params = [user_id, user_id, user_id, user_id]
            
            if section_filter == "midterm":
                sql += " AND s.name LIKE %s"
                params.append("%กลางภาค%")
            elif section_filter == "final":
                sql += " AND s.name LIKE %s"
                params.append("%ปลายภาค%")
                
            sql += " ORDER BY c.chapter_no"
            
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        return {"success": True, "chapters": rows}
    finally:
        conn.close()

# # =====================================================
# #  อัปเดตโปรไฟล์นักศึกษา (ชื่อ, นามสกุล, อีเมล, รูปภาพ)
# # =====================================================
# AVATAR_UPLOAD_DIR = os.path.join(UPLOAD_DIR, "avatars")
# os.makedirs(AVATAR_UPLOAD_DIR, exist_ok=True)
# app.mount("/uploads/avatars", StaticFiles(directory=AVATAR_UPLOAD_DIR), name="avatars")

# from fastapi import Request # 👈 เช็กว่ามี import ตัวนี้ที่ด้านบนไฟล์แล้ว

# @app.put("/student/profile/{user_id}")
# def update_student_profile(
#     request: Request, # 👈 เพิ่ม request เข้ามา
#     user_id: int,
#     first_name: str = Form(...),
#     last_name: str = Form(...),
#     email: str = Form(...),
#     file: UploadFile = File(None)
# ):
#     conn = get_conn()
#     try:
#         with conn.cursor() as c:
#             full_name = f"{first_name.strip()} {last_name.strip()}".strip()
            
#             pic_db_path = None   # เก็บลง DB เป็น relative path
#             pic_full_url = None  # ส่งกลับไปให้ Frontend เป็น full URL

#             if file and file.filename:
#                 ext = os.path.splitext(file.filename)[1].lower()
#                 if ext not in [".jpg", ".jpeg", ".png", ".webp"]:
#                     return {"success": False, "error": "รองรับเฉพาะไฟล์รูปภาพ .jpg .png .webp"}
                
#                 filename = f"avatar_{user_id}_{uuid.uuid4().hex[:6]}{ext}"
#                 filepath = os.path.join(AVATAR_UPLOAD_DIR, filename)
#                 with open(filepath, "wb") as f:
#                     f.write(file.file.read())
                
#                 # สร้าง Path ทั้ง 2 แบบ
#                 pic_db_path = f"/uploads/avatars/{filename}"
#                 # ดึง Base URL อัตโนมัติ (เช่น http://localhost:8000)
#                 base_url = str(request.base_url).rstrip("/")
#                 pic_full_url = f"{base_url}{pic_db_path}"

#             # อัปเดตลง Database
#             if pic_db_path:
#                 c.execute(
#                     "UPDATE users SET name=%s, email=%s, picture=%s WHERE user_id=%s",
#                     (full_name, email.strip(), pic_db_path, user_id)
#                 )
#             else:
#                 c.execute(
#                     "UPDATE users SET name=%s, email=%s WHERE user_id=%s",
#                     (full_name, email.strip(), user_id)
#                 )
#         conn.commit()
        
#         # 👇 ส่ง pic_full_url กลับไป
#         return {"success": True, "picture_url": pic_full_url}
        
#     except Exception as e:
#         conn.rollback()
#         return {"success": False, "error": f"Database Error: {str(e)}"}
#     finally:
#         conn.close()



# ----------------- เพิ่ม API สำหรับ แก้ไข / ลบ / ดึงข้อมูลอาจารย์รายคน -----------------

@app.get("/admin/teachers/{teacher_id}")
def get_teacher(teacher_id: int):
    conn = get_conn()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute("SELECT user_id AS id, name, email FROM users WHERE user_id = %s AND role = 1", (teacher_id,))
            row = cur.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบข้อมูลอาจารย์"}
        return {"success": True, "data": row}
    finally:
        conn.close()

class UpdateTeacherBody(BaseModel):
    name: str
    surname: str
    email: str

@app.put("/admin/teachers/{teacher_id}")
def update_teacher(teacher_id: int, body: UpdateTeacherBody):
    full_name = f"{body.name.strip()} {body.surname.strip()}".strip()
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # ตรวจสอบว่าอีเมลซ้ำกับคนอื่นไหม
            cur.execute("SELECT user_id FROM users WHERE email = %s AND user_id <> %s", (body.email.strip(), teacher_id))
            if cur.fetchone():
                return {"success": False, "error": "อีเมลนี้ถูกใช้งานโดยบัญชีอื่นแล้ว"}
            
            cur.execute(
                "UPDATE users SET name = %s, email = %s WHERE user_id = %s AND role = 1",
                (full_name, body.email.strip(), teacher_id)
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.delete("/admin/teachers/{teacher_id}")
def delete_teacher(teacher_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # เช็กก่อนว่าอาจารย์คนนี้ถูก Assign ไปสอนห้องไหนอยู่ไหม (กัน Foreign Key Error)
            cur.execute("SELECT id FROM class_groups WHERE teacher_id = %s OR assistant_id = %s LIMIT 1", (teacher_id, teacher_id))
            if cur.fetchone():
                return {"success": False, "error": "ลบไม่ได้! อาจารย์คนนี้กำลังสอนหรือเป็นผู้ช่วยในกลุ่มเรียนอยู่"}

            cur.execute("DELETE FROM users WHERE user_id = %s AND role = 1", (teacher_id,))
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

# ----------------- เพิ่ม API สำหรับ แก้ไข / ลบ / ดึงข้อมูลกลุ่มเรียน -----------------

@app.get("/admin/class-groups/{group_id}")
def get_class_group(group_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM class_groups WHERE id = %s", (group_id,))
            row = cur.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบข้อมูลกลุ่มเรียน"}
        return {"success": True, "data": row}
    finally:
        conn.close()

class UpdateGroupBody(BaseModel):
    term: str
    group_name: str
    detail: str
    teacher_id: int
    assistant_id: Optional[int] = None

@app.put("/admin/class-groups/{group_id}")
def update_class_group(group_id: int, body: UpdateGroupBody):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # ดึงชื่ออาจารย์ผู้สอน
            cur.execute("SELECT name FROM users WHERE user_id = %s AND role = 1", (body.teacher_id,))
            t = cur.fetchone()
            if not t: return {"success": False, "error": "ไม่พบอาจารย์ผู้สอน"}
            teacher_name = t["name"]

            # ดึงชื่อผู้ช่วยสอน (ถ้ามี)
            assistant_name = None
            if body.assistant_id:
                cur.execute("SELECT name FROM users WHERE user_id = %s AND role = 1", (body.assistant_id,))
                a = cur.fetchone()
                if a: assistant_name = a["name"]

            cur.execute(
                """
                UPDATE class_groups 
                SET term = %s, group_name = %s, course_title = %s, 
                    teacher_id = %s, teacher_name = %s, 
                    assistant_id = %s, teacher_assist = %s
                WHERE id = %s
                """,
                (body.term, body.group_name, body.detail, 
                 body.teacher_id, teacher_name, 
                 body.assistant_id, assistant_name, group_id)
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.delete("/admin/class-groups/{group_id}")
def delete_class_group(group_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # เช็กว่ามีนักศึกษาหรือยัง (ตาราง enrollments)
            cur.execute("SELECT id FROM enrollments WHERE class_group_id = %s LIMIT 1", (group_id,))
            if cur.fetchone():
                return {"success": False, "error": "ลบไม่ได้! มีนักศึกษาอยู่ในกลุ่มนี้แล้ว"}

            # ลบข้อมูล
            cur.execute("DELETE FROM class_groups WHERE id = %s", (group_id,))
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

# ----------------- เพิ่ม API สำหรับ แก้ไข / ลบ / ดึงข้อมูลใบงาน -----------------

@app.get("/admin/labs/{lab_id}")
def get_single_lab(lab_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute("SELECT * FROM lab WHERE id_lab = %s", (lab_id,))
            row = c.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบข้อมูลใบงาน"}
        return {"success": True, "data": row}
    finally:
        conn.close()

class UpdateLabBody(BaseModel):
    namelab: str
    detail: str
    chapter_id: int
    chapter_no: int

@app.put("/admin/labs/{lab_id}")
def update_lab(lab_id: int, body: UpdateLabBody):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            c.execute(
                """
                UPDATE lab 
                SET namelab = %s, detail = %s, labchapter = %s, lab_ofchapter = %s 
                WHERE id_lab = %s
                """,
                (body.namelab, body.detail, body.chapter_no, body.chapter_id, lab_id)
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.delete("/admin/labs/{lab_id}")
def delete_lab(lab_id: int):
    conn = get_conn()
    try:
        with conn.cursor() as c:
            # เช็กก่อนว่ามีนักศึกษาส่งงานข้อนี้แล้วหรือยัง ถ้ามีห้ามลบ
            c.execute("SELECT id FROM lab_submissions WHERE id_lab = %s LIMIT 1", (lab_id,))
            if c.fetchone():
                return {"success": False, "error": "ลบไม่ได้! มีนักศึกษาส่งงานใบงานนี้แล้ว"}
            
            c.execute("DELETE FROM lab WHERE id_lab = %s", (lab_id,))
        conn.commit()
        return {"success": True}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.delete("/admin/terms/{id_term}")
def delete_term(id_term: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # 1. เช็กว่ามีเทอมนี้ไหม
            cur.execute("SELECT term FROM term WHERE id_term = %s", (id_term,))
            t = cur.fetchone()
            if not t:
                return {"success": False, "error": "ไม่พบข้อมูลเทอมนี้"}
            
            term_name = t["term"]

            # 2. เช็กว่ามี "กลุ่มเรียน" ใช้งานเทอมนี้อยู่ไหม
            cur.execute("SELECT id FROM class_groups WHERE term = %s LIMIT 1", (term_name,))
            if cur.fetchone():
                return {"success": False, "error": "ลบไม่ได้! มีกลุ่มเรียนที่เปิดสอนในเทอมนี้อยู่"}

            # 3. เช็กว่ามี "บทเรียน" ผูกกับภาคเรียนของเทอมนี้อยู่ไหม
            cur.execute("""
                SELECT ch.id FROM chapters ch 
                JOIN sections s ON s.section_id = ch.section_id 
                WHERE s.id_term = %s LIMIT 1
            """, (id_term,))
            if cur.fetchone():
                return {"success": False, "error": "ลบไม่ได้! มีบทเรียนผูกอยู่ในเทอมนี้ กรุณาลบบทเรียนก่อน"}

            # 4. ลองลบ sections และ term
            try:
                cur.execute("DELETE FROM sections WHERE id_term = %s", (id_term,))
                cur.execute("DELETE FROM term WHERE id_term = %s", (id_term,))
                conn.commit()
                return {"success": True}
            except Exception as delete_err:
                # 👇 ถ้าติด FK มันจะกระโดดมาที่นี่ และโชว์สาเหตุจริงๆ
                conn.rollback()
                return {
                    "success": False, 
                    "error": f"ติด Foreign Key: {str(delete_err)}\n(ลองไปดูใน phpMyAdmin ว่ามีตารางไหนอ้างอิง term_id หรือ section_id นี้อยู่)"
                }

    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()

@app.get("/admin/terms/{id_term}")
def get_single_term(id_term: int):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM term WHERE id_term = %s", (id_term,))
            row = cur.fetchone()
        if not row:
            return {"success": False, "error": "ไม่พบข้อมูลเทอมนี้"}
        return {"success": True, "data": row}
    finally:
        conn.close()

class UpdateTermBody(BaseModel):
    semester: int
    year: int
    day_sob: str
    start_time: str
    end_time: str

@app.put("/admin/terms/{id_term}")
def update_term(id_term: int, body: UpdateTermBody):
    if body.semester not in (1, 2):
        return {"success": False, "error": "เทอมต้องเป็น 1 หรือ 2"}
    if not (2500 <= body.year <= 2700):
        return {"success": False, "error": "ปีการศึกษาไม่ถูกต้อง"}
    if body.start_time >= body.end_time:
        return {"success": False, "error": "เวลาเริ่มต้องน้อยกว่าเวลาสิ้นสุด"}

    term_name = f"เทอมที่ {body.semester} / {body.year}"

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # 1. เช็กว่าชื่อเทอมนี้มีคนอื่นใช้อยู่ไหม (ถ้าตั้งซ้ำกับเทอมอื่นจะฟ้อง)
            cur.execute("SELECT id_term FROM term WHERE term = %s AND id_term <> %s", (term_name, id_term))
            if cur.fetchone():
                return {"success": False, "error": f"{term_name} มีอยู่แล้ว"}

            # 2. อัปเดตตาราง term
            cur.execute(
                """UPDATE term 
                   SET term=%s, day_sob=%s, start_sob_time=%s, end_sob_time=%s, section=%s
                   WHERE id_term=%s""",
                (term_name, body.day_sob, body.start_time, body.end_time, body.semester, id_term)
            )
            
            # 3. อัปเดตตาราง sections ที่ผูกกับเทอมนี้
            cur.execute(
                """UPDATE sections 
                   SET name=%s, day_sob=%s, start_sob_time=%s, end_sob_time=%s
                   WHERE id_term=%s""",
                ("กลางภาค" if body.semester == 1 else "ปลายภาค", 
                 body.day_sob, body.start_time, body.end_time, id_term)
            )
        conn.commit()
        return {"success": True, "term": term_name}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"Database Error: {str(e)}"}
    finally:
        conn.close()
