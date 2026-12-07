"""Starts the web app: python app.py, then open http://127.0.0.1:5000
The app itself is in web/app.py and its pages in web/templates/."""
from web.app import HOST, PORT, app

if __name__ == "__main__":
    print(f"Open http://{HOST}:{PORT} in your browser (this computer only). Ctrl+C to stop.")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
