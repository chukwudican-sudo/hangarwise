FROM apache/airflow:3.4.1-python3.12
COPY requirements.txt /requirements.txt
# The constraints file is the exact set of library versions Airflow 3.4.1 was tested with.
RUN pip install --no-cache-dir -r /requirements.txt \
    --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.12.txt"
