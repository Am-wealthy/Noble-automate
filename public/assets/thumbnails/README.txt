Upload your raw thumbnail images into this folder (supported: .jpg, .jpeg, .png, .webp).

Rules used by the automation pipeline:
- Images are picked one by one in alphabetical order and used AS-IS (zero cropping, editing, or text added).
- Every used image is tracked by filename and SHA-256 hash in output_history/history.json and is NEVER reused.
- When the last image is used or this folder runs empty, the workflow logs a clear warning asking you to upload more images.
