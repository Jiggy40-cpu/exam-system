import tensorflow as tf

# Load your existing AI model (.h5 file)
model = tf.keras.models.load_model("reliable_proctoring_ai\models\FaceNet.h5")

# Convert to TensorFlow Lite
converter = tf.lite.TFLiteConverter.from_keras_model(model)
tflite_model = converter.convert()

# Save the converted model
with open("your_model.tflite", "wb") as f:
    f.write(tflite_model)

print("Model converted successfully! Saved as your_model.tflite")
