import sounddevice as sd
import queue
import json
from vosk import Model, KaldiRecognizer
import os
import logging
from flask_socketio import SocketIO, emit

# Initialize logging
logging.basicConfig(level=logging.DEBUG)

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

def recognize_speech():
    """Process and recognize speech from microphone input"""
    recognizer = KaldiRecognizer(model, 16000)
    
    try:
        with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype='int16',
                               channels=1, callback=callback):
            logging.info("Listening for suspicious sounds...")
            while True:
                data = audio_queue.get()
                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    detected_text = result.get("text", "")
                    logging.info(f"Detected: {detected_text}")

                    # Basic rule-based approach to detect suspicious sounds
                    suspicious_keywords = ["help", "cheat", "answer", "copy", "whisper"]
                    if any(word in detected_text.lower() for word in suspicious_keywords):
                        logging.warning("[ALERT] Suspicious activity detected!")
                        emit('violation_alert', {
                            'student_id': session.get("student_id"),
                            'exam_id': session.get("exam_id"),
                            'violation_type': 'Suspicious Speech',
                            'transcript': detected_text
                        }, namespace='/proctor')
                        return "Suspicious activity detected!"
    except Exception as e:
        logging.error(f"Error in speech recognition: {e}")
