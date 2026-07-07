# 1. Use a lightweight Python base image
FROM python:3.10-slim

# 2. Set the working directory inside the container
WORKDIR /app

# 3. Copy the requirements file first (this caches dependencies so builds are faster later)
COPY requirements.txt .

# 4. Install your Python libraries
RUN pip install --no-cache-dir -r requirements.txt

# 5. Copy the rest of your project files (the .dockerignore will block the .venv and caches)
COPY . /app

# 6. Expose the FastAPI default port
EXPOSE 8000

# 7. Run the FastAPI application using uvicorn
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]