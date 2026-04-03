from flask import Flask, render_template, request, jsonify, redirect, url_for, session
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import os
import base64
from flask_migrate import Migrate
from deepface import DeepFace  
import tempfile
from datetime import datetime
from datetime import timedelta
from flask_session import Session
import cv2
import numpy as np
from flask_socketio import SocketIO, emit
import speech_recognition as sr
import sys
import json
import threading
from voice_proctoring import recognize_speech
import mediapipe as mp
import logging
import threading
import queue
import json
import sounddevice as sd
from vosk import Model, KaldiRecognizer
from ultralytics import YOLO
import torch
from PIL import Image
from io import BytesIO  
import pytesseract
import re
from difflib import SequenceMatcher
import enum

# Initialize Flask app
app = Flask(__name__)
app.secret_key = "your_secret_key"

yolo_model = YOLO('yolov8m.pt')
random_capture_active = False

# Setup logging
logging.basicConfig(level=logging.WARNING)

# Load Vosk model
MODEL_PATH = "C:/Users/HP/Documents/exam-system/vosk-model-en-us-0.22"
if not os.path.exists(MODEL_PATH):
    raise Exception("Vosk model not found!")
model = Model(MODEL_PATH)

# Create a queue for audio data
audio_queue = queue.Queue()

def callback(indata, frames, time, status):
    """Callback function to collect audio data"""
    if status:
        logging.warning(f"Callback status: {status}")
    audio_queue.put(bytes(indata))

def get_user_violations(user_id, exam_id):
    violations = Violation.query.filter_by(student_id=user_id, exam_id=exam_id).count()
    return violations

socketio = SocketIO(app, cors_allowed_origins="*")  # Enable WebSockets
@socketio.on('connect')
def handle_connect():
    print("Proctor connected")

# Configuration
app.config["UPLOAD_FOLDER"] = "uploads"
app.config['MAX_CONTENT_LENGTH'] = 3000 * 1024 * 1024  # 3000MB
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{os.path.join(BASE_DIR, "exam_system.db")}'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = 'your_secret_key'
app.config["SESSION_TYPE"] = "filesystem"  # Use filesystem-based session storage
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_USE_SIGNER"] = True  # Helps prevent tampering
app.config["SESSION_COOKIE_HTTPONLY"] = True  # Protects cookies from JavaScript access
app.config["SESSION_COOKIE_SECURE"] = False  # Set to True if using HTTPS
Session(app)  # ✅ Initialize session management

# Database setup
db = SQLAlchemy(app)

# attach db to app
migrate = Migrate(app, db)

# Ensuring upload folder exists
if not os.path.exists(app.config["UPLOAD_FOLDER"]):
    os.makedirs(app.config["UPLOAD_FOLDER"])

# Login manager setup
login_manager = LoginManager()
login_manager.login_view = 'login'
login_manager.init_app(app)

class VerificationStatus(enum.Enum):
    """Verification status enumeration"""
    PENDING = "pending"
    VERIFIED = "verified"
    MANUAL_REVIEW = "manual_review"
    FAILED = "failed"
    REJECTED = "rejected"
    
#Database model
# User Model
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # student, proctor, admin
    
    #verification details 
    face_image_path = db.Column(db.String(200), nullable=True)
    document_path = db.Column(db.String(200), nullable=True)
    extracted_name = db.Column(db.String(100))  # Name extracted from ID
    name_match_score = db.Column(db.Float, default=0.0)  # 0-1 similarity score
    verification_status = db.Column(db.String(50), default='pending')  # pending, verified, manual_review, failed
    is_verified = db.Column(db.Boolean, default=False)
    # Additional Verification Metadata
    face_quality_score = db.Column(db.Float, nullable=True)  # Quality rating of face capture
    document_type = db.Column(db.String(50), nullable=True)  # passport, driver_license, national_id, etc.
    verification_attempt_count = db.Column(db.Integer, default=0)
    last_verification_attempt = db.Column(db.DateTime, nullable=True)
    verified_at = db.Column(db.DateTime, nullable=True)
    
    # Admin Notes (for manual review)
    verification_notes = db.Column(db.Text, nullable=True)
    verified_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)  # Admin who verified
    
    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
     # Relationship to verification logs
    verification_logs = db.relationship(
        'VerificationLog', 
        backref='user', 
        lazy='dynamic',
        cascade='all, delete-orphan'
    )
    
    # Self-referencing relationship for admin verification
    verified_users = db.relationship(
        'User',
        foreign_keys=[verified_by],
        remote_side=[id],
        backref='verified_by_admin'
    )
    def __repr__(self):
        return f'<User {self.email} - {self.verification_status}>'
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
     # ============ VERIFICATION METHODS ============
    
    def update_verification_status(self, status, notes=None):
        """
        Update verification status and log the change
        
        Args:
            status: VerificationStatus enum or string
            notes: Optional notes about the verification
        """
        if isinstance(status, VerificationStatus):
            self.verification_status = status.value
        else:
            self.verification_status = status
        
        self.updated_at = datetime.utcnow()
        
        if notes:
            self.verification_notes = notes
        
        # Update verified_at if status is verified
        if self.verification_status == VerificationStatus.VERIFIED.value:
            self.is_verified = True
            self.verified_at = datetime.utcnow()
        elif self.verification_status in [VerificationStatus.FAILED.value, VerificationStatus.REJECTED.value]:
            self.is_verified = False
    
    def record_verification_attempt(self, face_quality=None):
        """Record a verification attempt"""
        self.verification_attempt_count += 1
        self.last_verification_attempt = datetime.utcnow()
        if face_quality:
            self.face_quality_score = face_quality
    
    def can_attempt_verification(self, max_attempts=5):
        """Check if user can attempt verification (prevent brute force)"""
        return self.verification_attempt_count < max_attempts
    
    def is_verification_pending(self):
        """Check if verification is still pending"""
        return self.verification_status == VerificationStatus.PENDING.value
    
    def is_verification_manual_review(self):
        """Check if verification requires manual review"""
        return self.verification_status == VerificationStatus.MANUAL_REVIEW.value
    
    def get_verification_details(self):
        """Get comprehensive verification details"""
        return {
            'email': self.email,
            'username': self.username,
            'role': self.role,
            'is_verified': self.is_verified,
            'verification_status': self.verification_status,
            'extracted_name': self.extracted_name,
            'name_match_score': self.name_match_score,
            'face_quality_score': self.face_quality_score,
            'document_type': self.document_type,
            'verification_attempt_count': self.verification_attempt_count,
            'last_verification_attempt': self.last_verification_attempt,
            'verified_at': self.verified_at,
            'created_at': self.created_at,
        }


class VerificationLog(db.Model):
    """Log of verification attempts and results"""
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    
    # Submitted Information
    submitted_name = db.Column(db.String(100), nullable=False)
    extracted_name = db.Column(db.String(100), nullable=True)
    
    # Verification Scores
    name_match_score = db.Column(db.Float, nullable=True)
    face_quality_score = db.Column(db.Float, nullable=True)
    
    # Results
    verification_result = db.Column(
        db.String(50), 
        nullable=False
    )  # SUCCESS, FAILED, MANUAL_REVIEW
    verification_status = db.Column(db.String(50), nullable=True)
    
    # Document Info
    document_type = db.Column(db.String(50), nullable=True)
    document_hash = db.Column(db.String(255), nullable=True)  # Hash for duplicate detection
    
    # Error/Details
    error_message = db.Column(db.Text, nullable=True)
    additional_notes = db.Column(db.Text, nullable=True)
    
    # IP and User Agent for security audit
    ip_address = db.Column(db.String(45), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    
    # Timestamp
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    
    def __repr__(self):
        return f'<VerificationLog {self.user_id} - {self.verification_result}>'


class VerificationAudit(db.Model):
    """Audit trail for admin actions on verifications"""
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    
    # Action Details
    action = db.Column(db.String(50), nullable=False)  # approved, rejected, request_resubmit, etc.
    old_status = db.Column(db.String(50), nullable=True)
    new_status = db.Column(db.String(50), nullable=True)
    
    # Notes
    admin_notes = db.Column(db.Text, nullable=True)
    reason = db.Column(db.String(255), nullable=True)
    
    # Timestamp
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    
    # Relationship to admin user
    admin = db.relationship('User', foreign_keys=[admin_id], backref='verification_actions')
    
    def __repr__(self):
        return f'<VerificationAudit {self.user_id} - {self.action}>'
    #ffdf
def validate_face_quality(image):
    """
    Validate face image quality (brightness, blur detection, face size)
    """
    try:
        # Convert PIL image to numpy array
        img_array = np.array(image)
        
        # Convert to grayscale
        if len(img_array.shape) == 3:
            gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
        else:
            gray = img_array
        
        # Check brightness
        mean_brightness = np.mean(gray)
        if mean_brightness < 30 or mean_brightness > 220:
            return {
                "is_valid": False,
                "reason": "Poor lighting. Please capture in a well-lit area."
            }
        
        # Check for blur using Laplacian variance
        laplacian_variance = cv2.Laplacian(gray, cv2.CV_64F).var()
        if laplacian_variance < 100:
            return {
                "is_valid": False,
                "reason": "Image is blurry. Please capture a clear photo."
            }
        
        # Check image size
        if img_array.shape[0] < 200 or img_array.shape[1] < 200:
            return {
                "is_valid": False,
                "reason": "Image is too small. Please use a larger image."
            }
        
        return {
            "is_valid": True,
            "brightness": mean_brightness,
            "blur_score": laplacian_variance
        }
        
    except Exception as e:
        return {
            "is_valid": False,
            "reason": f"Could not validate image: {str(e)}"
        }


def extract_text_from_document(doc_path):
    """
    Extract text from ID document using Tesseract OCR
    """
    try:
        # Open image
        image = Image.open(doc_path)
        
        # Optional: Enhance image for better OCR
        # image = enhance_image_for_ocr(image)
        
        # Extract text
        text = pytesseract.image_to_string(image)
        
        return text
    except Exception as e:
        raise Exception(f"OCR extraction failed: {str(e)}")


def enhance_image_for_ocr(image):
    """
    Enhance image for better OCR results
    """
    img_array = np.array(image)
    
    # Convert to grayscale if needed
    if len(img_array.shape) == 3:
        gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
    else:
        gray = img_array
    
    # Apply bilateral filter to reduce noise while keeping edges
    enhanced = cv2.bilateralFilter(gray, 9, 75, 75)
    
    # Apply threshold to increase contrast
    _, enhanced = cv2.threshold(enhanced, 150, 255, cv2.THRESH_BINARY)
    
    return Image.fromarray(enhanced)


def extract_name_from_ocr(text):
    """
    Extract name from OCR text using regex patterns
    """
    text = text.upper().strip()
    
    # Common patterns for ID documents
    patterns = [
        r'NAME[:\s]*([A-Z\s]{5,50}?)(?=\n|$|DOB|DATE)',
        r'FULL NAME[:\s]*([A-Z\s]{5,50}?)(?=\n|$)',
        r'^([A-Z][A-Z\s]{5,30})$',  # Standalone line with all caps
        r'(?:MR|MS|MRS|DR)?\.?\s*([A-Z][A-Z\s]{4,40})(?=\s+(?:DOB|DATE|ID|NUMBER))',
    ]
    
    for pattern in patterns:
        matches = re.finditer(pattern, text, re.MULTILINE)
        for match in matches:
            name = match.group(1).strip()
            # Filter out common non-name text
            if not any(keyword in name for keyword in ['NUMBER', 'DATE', 'ISSUE', 'EXPIRES', 'ADDRESS']):
                # Clean up extra spaces
                name = ' '.join(name.split())
                if len(name.split()) >= 2:  # At least first and last name
                    return name
    
    # Fallback: take the first line that looks like a name
    for line in text.split('\n'):
        line = line.strip()
        words = line.split()
        if len(words) >= 2 and all(w.isalpha() for w in words):
            return line
    
    return None


def compare_names(input_name, document_name):
    """
    Compare user input name with extracted ID document name
    Returns similarity score 0-1
    """
    # Normalize both names
    name1 = normalize_name(input_name)
    name2 = normalize_name(document_name)
    
    # Exact match
    if name1 == name2:
        return 1.0
    
    # Calculate similarity score using multiple methods
    
    # Method 1: Sequence matching (0-1)
    similarity = SequenceMatcher(None, name1, name2).ratio()
    
    # Method 2: Check if parts match
    parts1 = set(name1.split())
    parts2 = set(name2.split())
    
    if parts1 and parts2:
        common_parts = parts1.intersection(parts2)
        part_similarity = len(common_parts) / max(len(parts1), len(parts2))
        
        # Weighted average
        similarity = (similarity + part_similarity) / 2
    
    return similarity


def normalize_name(name):
    """
    Normalize name for comparison
    """
    # Remove extra spaces
    name = ' '.join(name.split())
    # Convert to uppercase
    name = name.upper()
    # Remove common titles and prefixes
    name = re.sub(r'^(MR|MS|MRS|DR|PROF|SIR|MADAM)\.?\s+', '', name)
    # Remove punctuation
    name = re.sub(r'[.,\-]', '', name)
    
    return name.strip()


def log_verification_attempt(email, username, extracted_name, match_score, success):
    """
    Log verification attempts for audit trail
    """
    try:
        verification_log = VerificationLog(
            email=email,
            submitted_name=username,
            extracted_name=extracted_name,
            match_score=match_score,
            verification_result="SUCCESS" if success else "FAILED",
            timestamp=datetime.datetime.now()
        )
        db.session.add(verification_log)
        db.session.commit()
    except Exception as e:
        print(f"Error logging verification: {str(e)}")


    def get_student_performance(self, student_id):
        return ExamResult.query.filter_by(student_id=student_id).all()

#exam model
class Exam(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    date = db.Column(db.Date, nullable=False)
    time_limit = db.Column(db.Integer, nullable=False)
    
    # Relationships
    questions = db.relationship('Question', backref='exam', lazy=True)
    exam_results = db.relationship('ExamResult', backref='exam', lazy=True)

class Violation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    exam_id = db.Column(db.Integer, db.ForeignKey('exam.id'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    violation_type = db.Column(db.String(100), nullable=False)  # E.g., "Tab Switching"
    transcript = db.Column(db.Text, nullable=True)  # Store speech-to-text results
    screenshot = db.Column(db.String(255), nullable=True)  # Path to screen capture (if needed)
    violation_count = db.Column(db.Integer, default=1)  # Track repeat offenses
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<Violation {self.violation_type} by Student {self.student_id} at {self.timestamp}>"

#question model
class Question(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    exam_id = db.Column(db.Integer, db.ForeignKey('exam.id'), nullable=False)
    question_text = db.Column(db.Text, nullable=False)
    question_type = db.Column(db.String(50), nullable=False)
    options = db.Column(db.Text, nullable=True)  # Comma-separated options if applicable
    correct_answer = db.Column(db.String(255), nullable=False)

#exam result model
class ExamResult(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    exam_id = db.Column(db.Integer, db.ForeignKey('exam.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    score = db.Column(db.Float, nullable=True)
    status = db.Column(db.String(20), nullable=True)  # e.g., 'pass' or 'fail'
    date_taken = db.Column(db.Date, nullable=True) 
    
#student answer model
class StudentAnswer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, nullable=False)  
    exam_id = db.Column(db.Integer, db.ForeignKey('exam.id'), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey('question.id'), nullable=False)
    answer = db.Column(db.Text, nullable=False)
    is_correct = db.Column(db.Boolean, nullable=True)  
    
# Initialize Mediapipe Face Detection & Face Mesh
mp_face_detection = mp.solutions.face_detection
mp_face_mesh = mp.solutions.face_mesh

# Adjustable confidence thresholds
CONFIDENCE_THRESHOLDS = {
    'face_detection': 0.2,
    'face_mesh_detection': 0.2,
    'face_mesh_tracking': 0.2
}

# Initialize face detection and face mesh models using Mediapipe
face_detection = mp_face_detection.FaceDetection(min_detection_confidence=0.2)
face_mesh = mp_face_mesh.FaceMesh(min_detection_confidence=0.2, min_tracking_confidence=0.2)


# Load user for Flask-Login
@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Ensuring database tables exist
with app.app_context():
    db.create_all()
    
# Home route
@app.route('/')
def home():
    return render_template('home.html')

# User Registration route
@app.route("/uregister", methods=["GET", "POST"])
def uregister():
    if request.method == "POST":
        try:
            username = request.form.get("username")  
            email = request.form.get("email")
            password = request.form.get("password")
            role = request.form.get("userType")  
            face_data = request.form.get("faceData")
            id_data = request.form.get("idData")  # OCR text from frontend
            verification_status = request.form.get("verificationStatus")
            document = request.files.get("document")

            # Validate required fields
            if not username or not email or not password or not role:
                return jsonify({
                    "success": False, 
                    "message": "All fields are required"
                }), 400

            if not face_data or not document:
                return jsonify({
                    "success": False, 
                    "message": "Face capture and ID document are required"
                }), 400

            # Check if email already exists
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                return jsonify({
                    "success": False, 
                    "message": "Email already registered. Please log in."
                }), 400

            # ============ FACE VERIFICATION ============
            face_image_path = None
            face_quality = None
            
            if face_data:
                try:
                    # Decode and save face image
                    face_data_clean = face_data.replace("data:image/png;base64,", "")
                    face_image_path = os.path.join(
                        app.config["UPLOAD_FOLDER"], 
                        f"{email}_face.png"
                    )
                    
                    # Decode base64
                    face_image_bytes = base64.b64decode(face_data_clean)
                    face_image = Image.open(BytesIO(face_image_bytes))
                    
                    # Validate face quality
                    face_quality = validate_face_quality(face_image)
                    
                    if not face_quality["is_valid"]:
                        return jsonify({
                            "success": False, 
                            "message": f"Face quality issue: {face_quality['reason']}"
                        }), 400
                    
                    # Save face image
                    face_image.save(face_image_path)
                    
                except Exception as e:
                    return jsonify({
                        "success": False, 
                        "message": f"Error processing face image: {str(e)}"
                    }), 400

            # ============ ID DOCUMENT VERIFICATION ============
            doc_path = None
            extracted_name = None
            name_match_score = 0
            
            if document:
                try:
                    # Save document
                    doc_path = os.path.join(
                        app.config["UPLOAD_FOLDER"], 
                        f"{email}_{document.filename}"
                    )
                    document.save(doc_path)
                    
                    # Extract text from document using OCR
                    extracted_text = extract_text_from_document(doc_path)
                    
                    # Extract name from OCR text
                    extracted_name = extract_name_from_ocr(extracted_text)
                    
                    if not extracted_name:
                        return jsonify({
                            "success": False, 
                            "message": "Could not extract name from ID document. Please try a clearer image."
                        }), 400
                    
                    # Compare names
                    name_match_score = compare_names(username, extracted_name)
                    
                    if name_match_score < 0.7:  # Less than 70% match
                        return jsonify({
                            "success": False, 
                            "message": f"Name mismatch: You entered '{username}' but ID shows '{extracted_name}'. Please verify your information."
                        }), 400
                    
                except Exception as e:
                    return jsonify({
                        "success": False, 
                        "message": f"Error processing ID document: {str(e)}"
                    }), 400

            # ============ CREATE USER ACCOUNT ============
            try:
                hashed_password = generate_password_hash(password)

                user = User(
                    username=username,
                    email=email,
                    password_hash=hashed_password,
                    role=role,
                    face_image_path=face_image_path,
                    document_path=doc_path,
                    extracted_name=extracted_name,  # Store extracted name for audit
                    name_match_score=name_match_score,
                    verification_status=verification_status or "verified",
                    is_verified=True  # Mark as verified after passing checks
                )

                db.session.add(user)
                db.session.commit()

                return jsonify({
                    "success": True, 
                    "message": "Registration successful! Your identity has been verified. Redirecting to login..."
                }), 200

            except Exception as e:
                db.session.rollback()
                return jsonify({
                    "success": False, 
                    "message": f"Error creating account: {str(e)}"
                }), 500

        except Exception as e:
            db.session.rollback()
            print(f"Registration error: {str(e)}")
            return jsonify({
                "success": False, 
                "message": "An unexpected error occurred. Please try again."
            }), 500

    return render_template("uregister.html")



# User login route
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        data = request.json
        email = data.get("email")
        password = data.get("password")
        face_data = data.get("faceData")

        user = User.query.filter_by(email=email).first()

        if not user or not user.check_password(password):
            return jsonify({"success": False, "message": "Invalid email or password"}), 401

        # Face Recognition Check
        if face_data and user.face_image_path:
            try:
                face_data = face_data.replace("data:image/png;base64,", "")
                face_bytes = base64.b64decode(face_data)

                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_face_file:
                    temp_face_file.write(face_bytes)
                    temp_face_file_path = temp_face_file.name  

                result = DeepFace.verify(img1_path=temp_face_file_path, img2_path=user.face_image_path, model_name="Facenet", enforce_detection=False)
                os.remove(temp_face_file_path)

                if not result.get("verified", False):
                    return jsonify({"success": False, "message": "Face mismatch! Please try again."}), 403

            except Exception as e:
                return jsonify({"success": False, "message": f"Face recognition error: {str(e)}"}), 500

        login_user(user)
# ✅ Store user ID in session
        session["student_id"] = user.id  # Important step!
        session["student_name"] = user.username  # ✅ Store student name
        session["role"] = user.role  # Store user role too 
        session.permanent = True  # Keep session active

        role_redirects = {
            "student": "/student_dashboard",
            "proctor": "/proctor_dashboard",
            "admin": "/admin_dashboard"
        }

        return jsonify({
    "success": True,
    "message": "Login successful!",
    "redirect_url": role_redirects.get(user.role, "/dashboard"),
    "studentId": user.id  # Send studentId to frontend
})

    return render_template("login.html")

#forgot password route
@app.route('/forgot_password')
def forgot_password():
    return render_template('Forgot_Password.html')

# User logout
@app.route('/logout', methods=['GET'])
@login_required
def logout():
    logout_user()
    session.pop('student_id', None)
    session.pop('student_name', None)
    session.pop('role', None)
    return redirect(url_for('login'))

# student route
#student dashboard route
@app.route("/student_dashboard")
@login_required
def student_dashboard():
    student_id = session.get("student_id")
    if not student_id:
        return redirect(url_for("login", next="/student_dashboard"))
    student_name = session.get("student_name", "Unknown Student")
    exams = Exam.query.all()  # ✅ Fetch all exams
    print("Fetched exams:", exams)
    print("Student Name:", student_name)  

    return render_template("student_dashboard.html", student_name=student_name, exams=exams)

@app.route('/exam_start')
@login_required
def exam_start():
    exam_id = request.args.get('exam_id')
    if not exam_id:
        return "Exam ID is required!", 400  # Bad request if exam_id is missing

    # Store the exam_id in the session
    session["exam_id"] = exam_id
    session.permanent = True  # Ensure session persists

    exam = {"id": exam_id, "title": "Sample Exam"}  # Replace with actual database query

    print("Updated Session:", session)  # Debugging step

    return render_template('exam_start.html', exam=exam)

# Student Exam Flow route
@app.route('/exam_instructions')
@login_required
def exam_instructions():
    print("Session Data:", session)  # ✅ Debugging session storage

    exam_id = request.args.get("exam_id")  
    if not exam_id:
        return "Exam ID is required!", 400  
    
    return render_template('exam_instructions.html', exam_id=exam_id)

@app.route("/exam_interface")
@login_required
def exam_interface():
    exam_id = request.args.get("exam_id")
    if not exam_id:
        return "Exam ID is required!", 400  # Return error if missing

    # Fetch exam details from the database
    exam = Exam.query.get(exam_id)
    if not exam:
        return "Exam not found!", 404

    return render_template("exam_interface.html", exam=exam)

@app.route("/exam_submission")
@login_required
def exam_submission():
    exam_id = request.args.get("exam_id")
    if not exam_id:
        return "Exam ID is required!", 400

    # Retrieve logged-in student ID from session
    student_id = session.get("student_id")  # Ensure authentication sets this

    if not student_id:
        return redirect(url_for("login"))  # Redirect to login if not authenticated

    # Fetch student's submitted answers
    student_answers = StudentAnswer.query.filter_by(student_id=student_id, exam_id=exam_id).all()

    if not student_answers:
        return render_template("exam_submission.html", exam_id=exam_id, score=0, total_questions=0, results=[])

    # Fetch correct answers & calculate score
    results = []
    score = 0
    total_questions = len(student_answers)

    for ans in student_answers:
        question = Question.query.get(ans.question_id)
        if not question:
            continue  # Skip if the question does not exist

        correct_answer = question.correct_answer  # Ensure this column exists

        is_correct = ans.answer == correct_answer
        if is_correct:
            score += 1

        results.append({
            "question": question.question_text,  
            "your_answer": ans.answer,
            "correct_answer": correct_answer,
            "is_correct": is_correct
        })

    return render_template(
        "exam_submission.html",
        exam_id=exam_id,
        score=score,
        total_questions=total_questions,
        results=results
    )
    
@app.route("/performance_report")
@login_required
def performance_report():
    student_id = session.get("student_id")  # ✅ Use "student_id" instead of "user_id"
    print(f"Session Student ID: {student_id}")
    
    if not student_id:
        return redirect(url_for("login", next=request.url))  # Redirect to login if session is missing

    # Fetch student's performance data
    student = User.query.get(student_id)
    if not student:
        return "Student not found", 404

    # Fetch Exam Results
    performance_data = db.session.query(
        Exam.title.label("exam_name"),  
        ExamResult.score,
        ExamResult.date_taken
    ).join(Exam, Exam.id == ExamResult.exam_id).filter(ExamResult.user_id == student_id).all()

    # Debug statement to print performance data
    print("Performance Data:", performance_data)

    if not performance_data:
        print("No performance data found for student_id:", student_id)
        return "No performance data available", 404

    report_data = [
        {
            "exam_name": record.exam_name,
            "score": record.score if record.score is not None else "Not Graded",
            "date_taken": record.date_taken.strftime("%Y-%m-%d") if record.date_taken else "N/A"
        }
        for record in performance_data
    ]

    return render_template("performance_report.html", performance_data=report_data)

# Profile route
@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'POST':
        current_user.username = request.form.get('name')
        current_user.email = request.form.get('email')
        if request.form.get('password'):
            current_user.set_password(request.form.get('password'))

        db.session.commit()
        return redirect(url_for('student_dashboard'))

    return render_template('profile.html', user=current_user)

#api's
@app.route("/api/get_student_id")
def get_student_id():
    if "student_id" in session:
        return jsonify({"student_id": session["student_id"]})
    return jsonify({"error": "User not logged in"}), 401

@app.route("/get-exam-session", methods=["GET"])
@login_required
def get_exam_session():
    print("Session Data:", session)  # Debugging line

    student_id = session.get("student_id")
    exam_id = session.get("exam_id")  # Ensure exam_id is stored in session

    if not student_id or not exam_id:
        return jsonify({"success": False, "message": "Session data missing!"}), 401

    return jsonify({
        "success": True,
        "exam_id": exam_id,
        "student_id": student_id
    })

@app.route('/auto_submit', methods=['POST'])
def auto_submit():
    data = request.json
    student_id = data.get("student_id")
    exam_id = data.get("exam_id")

    if not student_id or not exam_id:
        return jsonify({"success": False, "message": "Missing student_id or exam_id"}), 400

    # Find the exam result entry
    exam_result = ExamResult.query.filter_by(user_id=student_id, exam_id=exam_id).first()
    if exam_result:
        exam_result.status = "auto-submitted"
        db.session.commit()
        return jsonify({"success": True})

    return jsonify({"success": False, "message": "Exam result not found"}), 404


# api facial authentication
@app.route("/api/exam_facial_auth", methods=["POST"])
def exam_facial_auth():
    try:
        # Ensure user is logged in
        if "user_email" not in session:
            app.logger.warning("User not logged in. Session data: %s", session)
            return jsonify({"success": False, "message": "User not logged in"}), 401

        user_email = session["user_email"]
        user = User.query.filter_by(email=user_email).first()

        if not user or not user.face_image_path:
            app.logger.warning("No registered face found for user: %s", user_email)
            return jsonify({"success": False, "message": "No registered face found"}), 400

        # Get the face data from the request
        data = request.json
        face_data = data.get("faceData")

        if not face_data:
            app.logger.warning("Face data not provided in request")
            return jsonify({"success": False, "message": "Face data not provided"}), 400

        # Decode the received face image
        face_data = face_data.replace("data:image/png;base64,", "")
        face_bytes = base64.b64decode(face_data)

        # Save the temporary image
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_face_file:
            temp_face_file.write(face_bytes)
            temp_face_file_path = temp_face_file.name  # Get file path

        # Compare with stored image
        result = DeepFace.verify(img1_path=temp_face_file_path, img2_path=user.face_image_path, model_name="Facenet", enforce_detection=False)

        # Remove temporary file
        os.remove(temp_face_file_path)

        if result.get("verified", False):
            return jsonify({"success": True, "message": "Facial authentication successful!"}), 200
        else:
            app.logger.warning("Face mismatch for user: %s", user_email)
            return jsonify({"success": False, "message": "Face mismatch! Please try again."}), 403

    except Exception as e:
        app.logger.error("Error during facial authentication: %s", str(e))
        return jsonify({"success": False, "message": f"Error: {str(e)}"}), 500
    
@app.route("/api/get_exam_questions", methods=["GET"])
def get_exam_questions():
    exam_id = request.args.get("exam_id")

    if not exam_id:
        return jsonify({"success": False, "message": "Exam ID is required!"}), 400

    # Fetch exam and its questions from the database
    exam = Exam.query.filter_by(id=exam_id).first()

    if not exam:
        return jsonify({"success": False, "message": "Exam not found!"}), 404

    # Fetch related questions
    questions = Question.query.filter_by(exam_id=exam_id).all()

    # Serialize questions
    questions_data = []
    for question in questions:
        questions_data.append({
        "id": question.id,
        "text": question.question_text,  # ✅ Correct field name
        "question_type": question.question_type,  # ✅ Include type if needed
        "options": question.options.split(",") if question.options else [],  # ✅ Handle null options
        "correct_answer": question.correct_answer  # ✅ Use correct field name
    })
    return jsonify({
        "success": True,
        "questions": questions_data,
        "duration": exam.time_limit  # ✅ Include duration (ensure this field exists in the Exam model)
    })

@app.route("/api/submit_exam", methods=["POST"])
@login_required
def submit_exam():
    try:
        student_id = session.get("student_id")
        if not student_id:
            return jsonify({"success": False, "message": "Student not authenticated!"}), 401

        data = request.get_json()
        print("Received data:", data)  

        if not data or "exam_id" not in data or "answers" not in data:
            return jsonify({"success": False, "message": "Exam ID and answers are required!"}), 400

        try:
            exam_id = int(data.get("exam_id", 0))
        except ValueError:
            return jsonify({"success": False, "message": "Invalid exam_id format!"}), 400

        answers = data["answers"]

        if not isinstance(answers, list) or len(answers) == 0:
            return jsonify({"success": False, "message": "Answers must be a non-empty list!"}), 400

        existing_answers = StudentAnswer.query.filter_by(student_id=student_id, exam_id=exam_id).all()
        if existing_answers:
            return jsonify({"success": False, "message": "Exam already submitted!"}), 400

        correct_answers = 0
        total_questions = len(answers)

        for answer in answers:
            print("Answer format:", answer)  

            question_id = answer.get("question_id")
            selected_option = answer.get("answer")  # ✅ Correct key

            if question_id is None:
                return jsonify({"success": False, "message": "Missing question_id in answers"}), 400

            if selected_option is None:
                return jsonify({"success": False, "message": f"Missing 'answer' for question {question_id}"}), 400

            question = Question.query.get(question_id)
            if not question:
                return jsonify({"success": False, "message": f"Question {question_id} not found!"}), 400

            if selected_option == question.correct_answer:
                correct_answers += 1

            student_answer = StudentAnswer(
                student_id=student_id,
                exam_id=exam_id,
                question_id=question_id,
                answer=selected_option
            )
            db.session.add(student_answer)

        score = (correct_answers / total_questions) * 100
        exam_result = ExamResult(
            exam_id=exam_id,
            user_id=student_id,
            score=score,
            status="pass" if score >= 50 else "fail",
            date_taken=datetime.utcnow()
        )
        db.session.add(exam_result)
        db.session.commit()
        return jsonify({"success": True, "message": "Exam submitted successfully!"})

    except Exception as e:
        print("Error submitting exam:", str(e))  
        return jsonify({"success": False, "message": f"Error: {str(e)}"}), 500  


@app.route("/api/get_exam_results/<int:exam_id>", methods=["GET"])
@login_required
def get_exam_results(exam_id):
    student_id = session.get("student_id")

    if not student_id:
        return jsonify({"success": False, "message": "Student not authenticated!"}), 401

    try:
        student_answers = StudentAnswer.query.filter_by(student_id=student_id, exam_id=exam_id).all()

        if not student_answers:
            return jsonify({"success": False, "message": "No results found!"}), 404

        correct_answers = 0
        wrong_answers = 0
        pending_review = 0
        missing_questions = []

        for ans in student_answers:
            question = Question.query.get(ans.question_id)

            if question is None:
                missing_questions.append(ans.question_id)
                pending_review += 1  
            elif ans.answer == question.correct_answer:
                correct_answers += 1
            else:
                wrong_answers += 1

        total_questions = correct_answers + wrong_answers + pending_review
        score = round((correct_answers / total_questions) * 100, 2) if total_questions > 0 else 0  

        return jsonify({
            "success": True,
            "score": score,
            "correct_answers": correct_answers,
            "wrong_answers": wrong_answers,
            "pending_review": pending_review,
            "missing_questions": missing_questions
        })

    except Exception as e:
        print("Error fetching results:", str(e))
        return jsonify({"success": False, "message": "Internal server error"}), 500


# Admin Dashboard Route
@app.route('/admin_dashboard')
@login_required
def admin_dashboard():
    if current_user.role != 'admin':
        return redirect(url_for('home'))
    return render_template('admin_dashboard.html')

# Exam Creation Page
@app.route('/admin/exam_creation')
@login_required
def exam_creation():
    if current_user.role != 'admin':
        return redirect(url_for('home'))
    return render_template('exam_creation.html')

# API: Delete Exam
@app.route('/api/delete_exam/<int:exam_id>', methods=['DELETE'])
@login_required
def delete_exam(exam_id):
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    exam = Exam.query.get_or_404(exam_id)
    
    # Delete associated questions
    questions = Question.query.filter_by(exam_id=exam.id).all()
    for question in questions:
        db.session.delete(question)

    db.session.delete(exam)
    db.session.commit()
    return jsonify({'success': True, 'message': 'Exam and associated questions deleted successfully'})

#View Exams route
@app.route('/view_exams')
@login_required
def view_exams():
    if current_user.role != 'admin':
        return "Unauthorized access", 403
    return render_template('view_exams.html')

# Route for serving the edit exam page
@app.route('/edit_exam/<int:exam_id>', methods=['GET'])
@login_required
def edit_exam_page(exam_id):  
    if current_user.role != 'admin':
        return "Unauthorized", 403

    exam = Exam.query.get_or_404(exam_id)
    return render_template('edit_exam.html', exam=exam)

# Edit question route
@app.route('/edit_question/<int:exam_id>', methods=['GET', 'POST'])
def edit_question(exam_id):
    exam = Exam.query.get(exam_id)
    if not exam:
        return "Exam not found", 404
    
    questions = Question.query.filter_by(exam_id=exam_id).all()

    return render_template('edit_question.html', exam=exam, questions=questions)

# Admin Analytics route
@app.route('/admin/admin_analytics')
@login_required
def admin_analytics():
    if current_user.role != 'admin':
        return redirect(url_for('home'))
    return render_template('admin_analytics.html')

#API's
# API: Get participation data
@app.route('/api/get_participation_data', methods=['GET'])
@login_required
def get_participation_data():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    # Fetch participation rates for each exam
    exams = Exam.query.all()
    labels = [exam.title for exam in exams]
    participation_rates = []

    for exam in exams:
        total_students = User.query.filter_by(role='student').count()
        participated_students = StudentAnswer.query.filter_by(exam_id=exam.id).distinct(StudentAnswer.student_id).count()
        participation_rate = (participated_students / total_students) * 100 if total_students > 0 else 0
        participation_rates.append(participation_rate)

    data = {
        'labels': labels,
        'participationRates': participation_rates
    }
    return jsonify(data)

@app.route('/api/get_proctoring_data', methods=['GET'])
@login_required
def get_proctoring_data():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    # Fetch proctoring data
    no_violations = Violation.query.filter_by(violation_type='none').count()
    warnings_issued = Violation.query.filter_by(violation_type='warning').count()
    exams_terminated = Violation.query.filter_by(violation_type='terminated').count()

    data = {
        'noViolations': no_violations,
        'warningsIssued': warnings_issued,
        'examsTerminated': exams_terminated
    }
    return jsonify(data)

@app.route('/api/get_activity_data', methods=['GET'])
@login_required
def get_activity_data():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    # Fetch exam completion rates over the past few months
    labels = ['Jan', 'Feb', 'Mar', 'Apr']
    completion_rates = []

    for i in range(1, 5):
        month_start = datetime(2025, i, 1)
        month_end = datetime(2025, i + 1, 1) if i < 4 else datetime(2025, 4, 30)
        total_exams = Exam.query.filter(Exam.date.between(month_start, month_end)).count()
        completed_exams = ExamResult.query.filter(ExamResult.date_taken.between(month_start, month_end)).count()
        completion_rate = (completed_exams / total_exams) * 100 if total_exams > 0 else 0
        completion_rates.append(completion_rate)

    data = {
        'labels': labels,
        'completionRates': completion_rates
    }
    return jsonify(data)

# API: Get Exam Count
@app.route('/api/get_exam_count', methods=['GET'])
@login_required
def get_exam_count():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403
    return jsonify({'success': True, 'count': Exam.query.count()})

# API: Get Pass Rate
@app.route('/api/get_pass_rate', methods=['GET'])
@login_required
def get_pass_rate():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403
    
    total_exams = ExamResult.query.count()
    passed_exams = ExamResult.query.filter_by(status='pass').count()
    pass_rate = (passed_exams / total_exams) * 100 if total_exams > 0 else 0
    return jsonify({'success': True, 'rate': round(pass_rate, 2)})

# API: Get Reported Issues Count
@app.route('/api/get_issues_reported', methods=['GET'])
@login_required
def get_issues_reported():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403
    return jsonify({'success': True, 'count': Violation.query.count()})

# API: Create Exam
@app.route('/api/create_exam', methods=['POST'])
@login_required
def create_exam():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    try:
        data = request.get_json()

        if not isinstance(data, dict):  # Ensure JSON is a dictionary
            return jsonify({'success': False, 'message': 'Invalid JSON format'}), 400

        # Extract and validate required fields
        title = data.get('title')
        date_str = data.get('date')
        time_limit = data.get('time_limit')
        questions = data.get('questions', [])

        if not title or not date_str or not time_limit:
            return jsonify({'success': False, 'message': 'Missing required fields'}), 400

        try:
            exam_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            return jsonify({'success': False, 'message': 'Invalid date format, expected YYYY-MM-DD'}), 400

        new_exam = Exam(
            title=title,
            date=exam_date,
            time_limit=int(time_limit),
        )

        db.session.add(new_exam)
        db.session.commit()

        # Ensure questions are a list
        if not isinstance(questions, list):
            return jsonify({'success': False, 'message': 'Questions must be a list'}), 400

        # Add questions
        question_objects = []
        for q in questions:
            if not isinstance(q, dict):
                return jsonify({'success': False, 'message': 'Each question must be a dictionary'}), 400

            question_text = q.get('question_text')
            question_type = q.get('question_type')
            options = q.get('options', [])
            correct_answer = q.get('correct_answer')

            if not question_text or not question_type or correct_answer is None:
                return jsonify({'success': False, 'message': 'Missing required question fields'}), 400

            question_objects.append(
                Question(
                    exam_id=new_exam.id,
                    question_text=question_text,
                    question_type=question_type,
                    options=','.join(options) if options else None,
                    correct_answer=correct_answer
                )
            )

        db.session.add_all(question_objects)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Exam created successfully!'}), 201

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(e)}), 500

    
@app.route('/api/get_exams', methods=['GET'])
def get_exams():
    print("Session Data:", session)  # ✅ Debug session
    if "student_id" not in session:
        return jsonify({"success": False, "message": "Unauthorized access"}), 401  # ❌ No redirect!

    try:
        exams = Exam.query.all()
        
        if not exams:
            return jsonify({'success': True, 'message': 'No exams available', 'exams': []})

        exam_list = [{
            'id': exam.id,
            'title': exam.title,
            'date': exam.date.strftime("%Y-%m-%d"),
            'time_limit': exam.time_limit.total_seconds() // 60 if isinstance(exam.time_limit, timedelta) else exam.time_limit
        } for exam in exams]

        return jsonify({'success': True, 'exams': exam_list})

    except Exception as e:
        return jsonify({'success': False, 'message': 'An error occurred while fetching exams', 'error': str(e)}), 500

# API for updating the exam details
@app.route('/api/edit_exam/<int:exam_id>', methods=['PUT'])
@login_required
def edit_exam(exam_id):  # Keep the original name for API
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'Invalid request data'}), 400

        exam = Exam.query.get_or_404(exam_id)
        exam.title = data.get('title', exam.title)
        exam.date = datetime.strptime(data.get('date', str(exam.date)), "%Y-%m-%d").date()
        exam.time_limit = int(data.get('time_limit', exam.time_limit))

        db.session.commit()
        return jsonify({'success': True, 'message': 'Exam updated successfully!'}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(e)}), 500

# API: Update Exam
@app.route('/api/update_exam', methods=['PUT'])
@login_required
def update_exam():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    data = request.json
    exam = Exam.query.get(data['id'])
    
    if not exam:
        return jsonify({'success': False, 'message': 'Exam not found'}), 404

    exam.title = data['title']
    exam.date = datetime.strptime(data['date'], "%Y-%m-%d")
    exam.time_limit = data['time_limit']

    db.session.commit()

    return jsonify({'success': True, 'message': 'Exam updated successfully!'}), 200

# API: Update question
@app.route('/api/update_question', methods=['PUT'])
@login_required
def update_question():
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    data = request.json
    question = Question.query.get(data['id'])

    if not question:
        return jsonify({'success': False, 'message': 'Question not found'}), 404

    question.text = data['text']
    question.options = data['options']
    question.correct_answer = data['correct_answer']

    db.session.commit()

    return jsonify({'success': True, 'message': 'Question updated successfully!'}), 200


@app.route('/report-violation', methods=['POST'])
def report_violation(data=None):
    try:
        if not data:
            data = request.json
        exam_id = data.get("exam_id")
        student_id = data.get("student_id")
        violation_type = data.get("violation_type")
        transcript = data.get("transcript", None)

        if not exam_id or not student_id:
            logging.error("exam_id or student_id is None")
            return jsonify({"message": "exam_id or student_id is None"}), 400

        # Save Screenshot if Available
        screenshot_data = data.get("screenshot", None)
        screenshot_path = None
        if screenshot_data:
            filename = f"screenshots/{student_id}_{exam_id}_{datetime.utcnow().timestamp()}.png"
            screenshot_path = os.path.join("static", filename)
            with open(screenshot_path, "wb") as f:
                f.write(base64.b64decode(screenshot_data.split(",")[1]))

        # Check if this student already has a violation in this exam
        existing_violation = Violation.query.filter_by(exam_id=exam_id, student_id=student_id, violation_type=violation_type).first()

        if existing_violation:
            existing_violation.violation_count += 1
        else:
            new_violation = Violation(
                exam_id=exam_id,
                student_id=student_id,
                violation_type=violation_type,
                transcript=transcript,
                screenshot=screenshot_path
            )
            db.session.add(new_violation)

        db.session.commit()

        # Emit real-time update to proctor dashboard
        socketio.emit('new_violation', {
            'exam_id': exam_id,
            'student_id': student_id,
            'violation_type': violation_type,
            'transcript': transcript,
            'screenshot': screenshot_path
        })

        # Check for violations and log out if necessary
        check_violations(student_id, exam_id)

        return jsonify({"message": "Violation logged successfully"}), 200
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Error reporting violation: {e}")
        return jsonify({"message": "Internal Server Error"}), 500
        
    
def check_violations(student_id, exam_id):
    try:
        # Get all violations for the student in the given exam
        violations = Violation.query.filter_by(exam_id=exam_id, student_id=student_id).all()

        # Count total violations
        total_violations = sum(v.violation_count for v in violations)

        # Define the maximum number of allowed violations
        MAX_VIOLATIONS = 3

        if total_violations >= MAX_VIOLATIONS:
            # Log out the student
            custom_logout_user(student_id)

            # Emit real-time update to proctor dashboard
            socketio.emit('student_logged_out', {
                'exam_id': exam_id,
                'student_id': student_id
            })

            return {"message": "Too many violations. Student has been logged out."}

    except Exception as e:
        app.logger.error(f"Error checking violations: {e}")
        return {"message": "Internal Server Error"}

def custom_logout_user(student_id):
    try:
        # Logic to log out the student
        session.pop('student_id', None)
        session.pop('student_name', None)
        session.pop('role', None)
        logout_user()  

        app.logger.info(f"Student {student_id} has been logged out due to multiple violations.")
    except Exception as e:
        app.logger.error(f"Error logging out student: {e}")
        
        
VIOLATION_LIMIT = 3  

@app.route('/proctor_dashboard')
def proctor_dashboard():
    violations = Violation.query.all()
    return render_template('proctor_dashboard.html', violations=violations)

@app.route('/proctoring_violation_report')
def proctoring_violation_report():
    return render_template('proctoring_violation_report.html')

@app.route('/check-violations/<int:student_id>/<int:exam_id>', methods=['GET'])
def check_violations(student_id, exam_id):
    """Checks if the student has exceeded the violation limit."""
    violation_count = Violation.query.filter_by(student_id=student_id, exam_id=exam_id).count()

    if violation_count >= VIOLATION_LIMIT:
        return jsonify({"auto_submit": True})
    
    return jsonify({"auto_submit": False})

@socketio.on('violation_alert')
def handle_violation(data):
    student_id = data['student_id']
    exam_id = data['exam_id']
    violation_type = data['violation_type']
    transcript = data.get('transcript', '')

    # Save to database
    new_violation = Violation(
        student_id=student_id,
        exam_id=exam_id,
        violation_type=violation_type,
        transcript=transcript
    )
    db.session.add(new_violation)
    db.session.commit()

    # Notify proctor
    socketio.emit('proctor_notification', {
        'student_id': student_id,
        'exam_id': exam_id,
        'violation_type': violation_type,
        'transcript': transcript
    })

@app.route('/get_violations', methods=['GET'])
def get_violations():
    violations = Violation.query.all()
    violations_list = [{
        "student_id": v.student_id,
        "exam_id": v.exam_id,
        "violation_type": v.violation_type,
        "transcript": v.transcript,
        "timestamp": v.timestamp.strftime('%Y-%m-%d %H:%M:%S')
    } for v in violations]
    
    return jsonify(violations_list)

    
@app.route('/log_violation', methods=['POST'])
@login_required
def log_violation():
    if current_user.role != 'proctor' and current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    data = request.json
    exam_id = data.get("exam_id")
    student_id = data.get("student_id")
    violation_type = data.get("violation_type")
    transcript = data.get("transcript", None)
    screenshot_data = data.get("screenshot", None)

    screenshot_path = None
    if screenshot_data:
        filename = f"screenshots/{student_id}_{exam_id}_{datetime.utcnow().timestamp()}.png"
        screenshot_path = os.path.join("static", filename)
        with open(screenshot_path, "wb") as f:
            f.write(base64.b64decode(screenshot_data.split(",")[1]))

    new_violation = Violation(
        exam_id=exam_id,
        student_id=student_id,
        violation_type=violation_type,
        transcript=transcript,
        screenshot=screenshot_path
    )
    db.session.add(new_violation)
    db.session.commit()
    
    return jsonify({'success': True, 'message': 'Violation logged successfully'}), 201

# Route for stopping the random capture process
@app.route('/stop_random_capture', methods=['POST'])
@login_required
def stop_random_capture():
    global random_capture_active
    random_capture_active = False
    return jsonify({"success": True, "message": "Random image capture stopped."})

# Route for starting the random capture process
@app.route('/start_random_capture', methods=['POST'])
@login_required
def start_random_capture():
    student_id = session.get("student_id")
    exam_id = session.get("exam_id")

    if not student_id or not exam_id:
        return jsonify({"success": False, "message": "Student not authenticated or exam not started!"}), 401

    global random_capture_active
    random_capture_active = True

    # Start a thread to capture images randomly
    thread = Thread(target=capture_images_randomly, args=(student_id, exam_id))
    thread.start()

    return jsonify({"success": True, "message": "Random image capture started."})

def capture_images_randomly(student_id, exam_id):
    cap = cv2.VideoCapture(0)  # Open the default camera
    while random_capture_active:
        time.sleep(random.randint(5, 15))  # Capture images at random intervals between 5 to 15 seconds
        ret, frame = cap.read()
        if not ret:
            break
        analyze_image(frame, student_id, exam_id)
    cap.release()

def analyze_image(frame, student_id, exam_id):
    # Perform object detection
    results = model(frame)

    # Check for multiple people in the frame
    num_people = sum(1 for result in results if result['label'] == 'person')
    if num_people > 1:
        # Log violation and log student out
        report_violation({
            'exam_id': exam_id,
            'student_id': student_id,
            'violation_type': 'Multiple People Detected'
        })
        custom_logout_user(student_id)

@app.route('/analyze_image', methods=['POST'])
@login_required
def analyze_image():
    student_id = session.get("student_id")
    exam_id = session.get("exam_id")

    if not student_id or not exam_id:
        return jsonify({"success": False, "message": "Student not authenticated or exam not started!"}), 401

    image_data = request.json.get("imageData")

    if not image_data:
        return jsonify({"success": False, "message": "No image data provided!"}), 400

    # Decode the image data
    image_data = image_data.split(",")[1]
    image_bytes = base64.b64decode(image_data)
    image = Image.open(BytesIO(image_bytes))

    # Convert image to NumPy array and ensure correct format
    image_np = np.array(image)
    image_np = cv2.cvtColor(image_np, cv2.COLOR_RGB2BGR)  # Convert to OpenCV BGR format

    # Perform object detection
    print(type(yolo_model))  
    results = yolo_model.predict(image_np)  # Use yolo_model instead of model

  # ✅ Correct way to run YOLOv8

    # Extract detections (person is class 0 in YOLO)
    num_people = sum(1 for obj in results[0].boxes.cls if int(obj) == 0)

    if num_people > 1:
        # Log violation and log student out
        report_violation({
            'exam_id': exam_id,
            'student_id': student_id,
            'violation_type': 'Multiple People Detected'
        })
        custom_logout_user(student_id)
        return jsonify({"success": False, "message": "Multiple people detected! You have been logged out.", "logout": True})

    return jsonify({"success": True, "message": "No violations detected."})

def verify_face(face_data, registered_image_path):
    if not os.path.exists(registered_image_path):
        print("Registered face image not found!")
        return False

    try:
        face_data = face_data.replace("data:image/png;base64,", "")
        face_bytes = base64.b64decode(face_data)

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_face_file:
            temp_face_file.write(face_bytes)
            temp_face_file_path = temp_face_file.name

        result = DeepFace.verify(img1_path=temp_face_file_path, img2_path=registered_image_path, model_name="Facenet", enforce_detection=False)
        os.remove(temp_face_file_path)

        return result.get("verified", False)
    except Exception as e:
        print(f"Error: {e}")
        return False

@app.route("/verify_face_during_exam", methods=["POST"])
@login_required
def verify_face_during_exam_route():
    student_id = session.get("student_id")
    email = current_user.email  # Use the current user's email
    if not email:
        return jsonify({"success": False, "message": "User email not found!"}), 401

    face_data = request.json.get("faceData")
    registered_image_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{email}_face.png")

    if not face_data:
        return jsonify({"success": False, "message": "Face data is required!"}), 400

    if not os.path.exists(registered_image_path):
        print("Registered face image not found!")
        return jsonify({"success": False, "message": "Registered face image not found!"}), 400

    verified = verify_face(face_data, registered_image_path)
    if verified:
        return jsonify({"success": True, "message": "Face verified successfully!"})
    else:
        # Log the student out and redirect to the login page
        custom_logout_user(student_id)
        return jsonify({"success": False, "message": "Face verification failed! You have been logged out."}), 403
    
@app.route('/verify_student', methods=['POST'])
def verify_student():
    email = request.form.get("email")  # Get email from request
    if not email:
        return jsonify({"status": "Error", "alert": "Email is required!"})

    # Set the face image path dynamically
    student_face_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{email}_face.png")

    if not os.path.exists(student_face_path):
        return jsonify({"status": "Error", "alert": "Registered face image not found!"})

    return jsonify({"status": "Success", "alert": "Face image found!"})

@app.route('/start_voice_proctoring', methods=['POST'])
@login_required
def start_voice_proctoring():
    student_id = session.get("student_id")
    exam_id = session.get("exam_id")
    if not student_id or not exam_id:
        logging.warning("Student not authenticated or exam not started")
        return jsonify({"success": False, "message": "Student not authenticated or exam not started!"}), 401

    try:
        # Start the speech recognition directly without threading
        result = recognize_speech(student_id, exam_id)
        logging.info(f"Voice proctoring started for student {student_id}")
        return jsonify({"success": True, "message": f"Voice proctoring started! Result: {result}"})
    except Exception as e:
        logging.error(f"Error starting voice proctoring: {e}")
        return jsonify({"success": False, "message": "Failed to start voice proctoring!"}), 500
    

def recognize_speech(student_id, exam_id):
    """Process and recognize speech from microphone input"""
    recognizer = KaldiRecognizer(model, 16000)
    last_detected_text = None
    
    logging.info("Starting speech recognition...")
    try:
        with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype='int16',
                               channels=1, callback=callback):
            logging.info("Listening for suspicious sounds...")
            while True:
                data = audio_queue.get()
                
                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    detected_text = result.get("text", "").strip()
                    logging.debug(f"Recognition result: {result}")

                    if detected_text and detected_text != last_detected_text:
                        logging.info(f"Detected: {detected_text}")
                        last_detected_text = detected_text

                        if detected_text:  # Any detected speech is considered a violation
                            logging.warning("[ALERT] Talking detected!")
                            with app.app_context():
                                with app.test_request_context():
                                    socketio.emit('violation_alert', {
                                        'student_id': student_id,
                                        'exam_id': exam_id,
                                        'violation_type': 'Talking Detected',
                                        'transcript': detected_text
                                    }, namespace='/proctor')
                                    report_violation({
                                        'exam_id': exam_id,
                                        'student_id': student_id,
                                        'violation_type': 'Talking Detected',
                                        'transcript': detected_text
                                    })
                                    check_violations(student_id, exam_id)
                    else:
                        logging.debug("No new detected text or empty detection.")
    except Exception as e:
        logging.error(f"Error in speech recognition: {e}")


@app.route("/violations", methods=["GET"])
def view_violations():
    violations = Violation.query.order_by(Violation.timestamp.desc()).all()
    return jsonify([
        {
            "exam_id": v.exam_id,
            "student_id": v.student_id,
            "violation_type": v.violation_type,
            "transcript": v.transcript,
            "timestamp": v.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        }
        for v in violations
    ])
    
@app.route("/debug_session")
def debug_session():
    return jsonify({
        "student_id": session.get("student_id"),
        "role": session.get("role")
    })


@app.route("/debug_exam_results")
def debug_exam_results():
    student_id = session.get("student_id")
    if not student_id:
        return "No student ID in session"

    exam_results = ExamResult.query.filter_by(user_id=student_id).all()
    return jsonify([{
        "id": result.id,
        "user_id": result.user_id,
        "exam_id": result.exam_id,
        "score": result.score,
        "status": result.status,
        "date_taken": result.date_taken
    } for result in exam_results])

@app.route("/debug_all_exam_results")
def debug_all_exam_results():
    exam_results = ExamResult.query.all()
    return jsonify([{
        "id": result.id,
        "user_id": result.user_id,
        "exam_id": result.exam_id,
        "score": result.score,
        "status": result.status,
        "date_taken": result.date_taken
    } for result in exam_results])
    
# Run app
if __name__ == '__main__':
    socketio.run(app, debug=True)