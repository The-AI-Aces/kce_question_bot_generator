// proctoring.js — face-count monitoring for test-taking page

let violationCount = 0;
const VIOLATION_THRESHOLD = 3;   // consecutive bad frames before auto-submit
const CHECK_INTERVAL_MS = 1500;
let monitorInterval = null;
let modelsLoaded = false;

async function loadFaceModels() {
  if (modelsLoaded) return;
  await faceapi.nets.tinyFaceDetector.loadFromUri('/static/models');
  modelsLoaded = true;
}

async function startProctoring(videoElId, onAutoSubmit, onWarning) {
  const videoEl = document.getElementById(videoElId);

  // Ask for webcam access
  const stream = await navigator.mediaDevices.getUserMedia({ video: true });
  videoEl.srcObject = stream;
  await videoEl.play();

  await loadFaceModels();

  monitorInterval = setInterval(async () => {
    const detections = await faceapi.detectAllFaces(
      videoEl,
      new faceapi.TinyFaceDetectorOptions()
    );

    if (detections.length >= 2) {
      violationCount++;
      if (onWarning) onWarning(violationCount, VIOLATION_THRESHOLD);

      if (violationCount >= VIOLATION_THRESHOLD) {
        stopProctoring();
        onAutoSubmit('Multiple faces detected. Test submitted automatically.');
      }
    } else if (detections.length === 0) {
      // Optional: warn if no face visible at all
      if (onWarning) onWarning(violationCount, VIOLATION_THRESHOLD, 'no_face');
    } else {
      violationCount = 0; // clean frame, reset
    }
  }, CHECK_INTERVAL_MS);
}

function stopProctoring() {
  if (monitorInterval) clearInterval(monitorInterval);
  monitorInterval = null;
}