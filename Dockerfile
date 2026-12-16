# 1. Use a lightweight Python base image
FROM python:3.10-slim

# 2. Set the working directory inside the container
WORKDIR /app

# 3. Copy the requirements file first (this caches dependencies so builds are faster later)
COPY requirements.txt .

# 4. Install your Python libraries
RUN pip install --no-cache-dir -r requirements.txt

# 5. Copy the rest of your project files (the .dockerignore blocks .venv + caches)
#    This includes the structured Knowledge Base in kb/ (manifest, cluster map,
#    usecases, machines, standards) which the pipeline reads at runtime.
COPY . /app

# 6. The runtime cache/output dirs are excluded by .dockerignore, so create
#    them fresh inside the container. On EC2 you can mount a volume here to
#    persist the RCA archive + generated reports across restarts.
RUN mkdir -p /app/rca_output /app/reports_cache /app/runs_cache

# 7. Expose the FastAPI default port
EXPOSE 8000

# 8. Run the FastAPI application using uvicorn
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]