from flask import render_template, request, jsonify, redirect, url_for, session
from flask_login import login_user, login_required, logout_user, current_user

from app.models import User, Exam, Question, ExamResult, StudentAnswer, Violation
from werkzeug.security import generate_password_hash, check_password_hash
from deepface import DeepFace
import os
import base64
import logging
import tempfile
from datetime import datetime
import cv2
import numpy as np
from flask_socketio import emit

# Home route
@app.route('/')
def home():
    return render_template('home.html')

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
            document = request.files.get("document")

            # Validate required fields
            if not username or not email or not password or not role:
                return jsonify({"success": False, "message": "All fields are required"}), 400

            # Check if email already exists
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                return jsonify({"success": False, "message": "Email already registered. Please log in."}), 400

            # Save face image
            face_image_path = None
            if face_data:
                face_data = face_data.replace("data:image/png;base64,", "")
                face_image_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{email}_face.png")
                with open(face_image_path, "wb") as f:
                    f.write(base64.b64decode(face_data))

            # Save ID Document
            doc_path = None
            if document:
                doc_path = os.path.join(app.config["UPLOAD_FOLDER"], document.filename)
                document.save(doc_path)

            # Hash the password before storing
            hashed_password = generate_password_hash(password)

            # Create User Object with all required fields
            user = User(
                username=username,  # Ensure username is not None
                email=email,
                password_hash=hashed_password,  # Include password hash
                role=role,
                face_image_path=face_image_path,
                document_path=doc_path
            )

            db.session.add(user)
            db.session.commit()

            return jsonify({"success": True, "message": "Registration successful! Redirecting to login..."}), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({"success": False, "message": f"Error: {str(e)}"}), 500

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
@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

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

    # Fetch the exam details from the database (this is a placeholder)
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
    
    if not student_id:
        return redirect(url_for("login", next=request.url))  # Redirect to login if session is missing

    # Fetch student's performance data
    student = User.query.get(student_id)
    if not student:
        return "Student not found", 404

    performance_data = db.session.query(
    Exam.title.label("exam_name"),  
    ExamResult.score,
    ExamResult.date_taken
).join(Exam, Exam.id == ExamResult.exam_id).filter(ExamResult.user_id == student_id).all()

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
    """Auto-submits the exam if the student exceeds violations."""
    data = request.json
    print("Auto-submit request data:", data)  # Debugging line

    student_id = data.get("student_id")
    exam_id = data.get("exam_id")

    if not exam_id:
        return jsonify({"success": False, "error": "Exam ID missing"}), 400

    # Find the exam result entry
    exam_result = ExamResult.query.filter_by(student_id=student_id, exam_id=exam_id).first()
    if exam_result:
        exam_result.status = "auto-submitted"
        db.session.commit()
        return jsonify({"success": True})

    return jsonify({"success": False, "error": "Exam not found"}), 400

# Route to process frame
@app.route('/process_frame', methods=['POST'])
def process_frame():
    logging.info("Received frame for processing")

    # Check if frame is present in the request
    if 'frame' not in request.files:
        logging.error("No frame provided")
        return jsonify({"status": "Error", "alert": "No frame provided"})

    # Read the frame from the request
    file = request.files['frame']
    image_np = np.frombuffer(file.read(), np.uint8)
    image = cv2.imdecode(image_np, cv2.IMREAD_COLOR)

    # Convert image to RGB (Mediapipe uses RGB format)
    rgb_image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

    # Detect faces using Mediapipe
    results = face_detection.process(rgb_image)
    
    if not results.detections:
        logging.warning("No face detected")
        return jsonify({"status": "No Face Detected", "alert": "Student not in frame"})

    face_count = len(results.detections)
    logging.info(f"Face detection results: {results.detections}")
    
    # Handle multiple faces detection
    if face_count > 1:
        logging.warning("Multiple faces detected")
        return jsonify({"status": "Multiple Faces Detected", "alert": "Possible cheating detected!"})

    # Face Recognition (Verify student identity using DeepFace)
    try:
        verification = DeepFace.verify(rgb_image, STUDENT_FACE_PATH, enforce_detection=False)
        logging.info(f"Face verification result: {verification}")
        
        if not verification["verified"]:
            logging.warning("Unauthorized face detected")
            return jsonify({"status": "Unauthorized Face", "alert": "Face does not match registered student!"})
    except Exception as e:
        logging.error(f"Face recognition error: {e}")
        return jsonify({"status": "Error", "alert": "Face recognition failed!"})

    # Head Movement Tracking (Check bounding box for suspicious movement)
    for detection in results.detections:
        bboxC = detection.location_data.relative_bounding_box
        ih, iw, _ = image.shape
        x, y, w, h = int(bboxC.xmin * iw), int(bboxC.ymin * ih), int(bboxC.width * iw), int(bboxC.height * ih)
        
        # Log bounding box values for debugging
        logging.debug(f"Bounding Box: x={x}, y={y}, w={w}, h={h}")
        
        # Adjusted thresholds for more sensitive head movement detection
        if x < 0.1 or x + w > 0.9:
            logging.warning("Suspicious head movement detected")
            return jsonify({"status": "Suspicious Head Movement", "alert": "Student is turning away!"})

    # Eye Gaze Detection (Using face landmarks)
    results_mesh = face_mesh.process(rgb_image)
    if results_mesh.multi_face_landmarks:
        for face_landmarks in results_mesh.multi_face_landmarks:
            left_eye = face_landmarks.landmark[33]  # Left eye
            right_eye = face_landmarks.landmark[263]  # Right eye
            nose_tip = face_landmarks.landmark[1]  # Nose tip

            # Compute relative position of eyes to nose
            eye_nose_ratio = abs(left_eye.x - nose_tip.x) / abs(right_eye.x - nose_tip.x)

            # Log eye-nose ratio for debugging
            logging.debug(f"Eye-Nose Ratio: {eye_nose_ratio}")

            # More reliable gaze check
            if eye_nose_ratio < 0.4 or eye_nose_ratio > 0.6:
                logging.warning("Student is not focused on the screen")
                return jsonify({"status": "Looking Away", "alert": "Student is not focused on screen!"})

    # If no violations detected, return success
    logging.info("Face verified, no violations detected")
    return jsonify({"status": "Face Verified", "alert": "No violations detected"})

# api facial authentication
@app.route("/api/exam_facial_auth", methods=["POST"])
def exam_facial_auth():
    try:
        # Ensure user is logged in
        if "user_email" not in session:
            return jsonify({"success": False, "message": "User not logged in"}), 401

        user_email = session["user_email"]
        user = User.query.filter_by(email=user_email).first()

        if not user or not user.face_image_path:
            return jsonify({"success": False, "message": "No registered face found"}), 400

        # Get the face data from the request
        data = request.json
        face_data = data.get("faceData")

        if not face_data:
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
            return jsonify({"success": False, "message": "Face mismatch! Please try again."}), 403

    except Exception as e:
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

            student_answer = StudentAnswer(
                student_id=student_id,
                exam_id=exam_id,
                question_id=question_id,
                answer=selected_option
            )
            db.session.add(student_answer)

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

# API: Delete Exam
@app.route('/api/delete_exam/<int:exam_id>', methods=['DELETE'])
@login_required
def delete_exam(exam_id):
    if current_user.role != 'admin':
        return jsonify({'success': False, 'message': 'Unauthorized access'}), 403

    exam = Exam.query.get(exam_id)
    if not exam:
        return jsonify({'success': False, 'message': 'Exam not found'}), 404

    db.session.delete(exam)
    db.session.commit()
    
    return jsonify({'success': True, 'message': 'Exam deleted successfully!'}), 200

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

@app.route('/report-violation', methods=['POST'])
def report_violation():
    data = request.json
    exam_id = data.get("exam_id")
    student_id = data.get("student_id")
    violation_type = data.get("violation_type")
    transcript = data.get("transcript", None)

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
    return jsonify({"message": "Violation logged successfully"}), 200

VIOLATION_LIMIT = 3  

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
    violations = Violation.query.order_by(Violation.timestamp.desc()).all()
    return jsonify([
        {
            'student_id': v.student_id,
            'exam_id': v.exam_id,
            'violation_type': v.violation_type,
            'transcript': v.transcript,
            'timestamp': v.timestamp.strftime('%Y-%m-%d %H:%M:%S')
        } for v in violations
    ])

    
@app.route('/log_violation', methods=['POST'])
def log_violation():
    data = request.json
    new_violation = Violation(
        student_id=data['student_id'],
        exam_id=data['exam_id'],
        violation_type=data['violation_type'],
        transcript=data.get('transcript', '')  # Default to empty if no transcript
    )
    db.session.add(new_violation)
    db.session.commit()
    return jsonify({'message': 'Violation logged successfully'}), 201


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

@socketio.on('connect')
def handle_connect():
    print("Proctor connected")

# More routes...
