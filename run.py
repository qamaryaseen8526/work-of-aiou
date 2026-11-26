from backend.app import app


if __name__ == "__main__":
    print("WORK OF AIOU is starting at http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
