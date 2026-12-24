"""Celery tasks for themes.

Minimal for now: Task 9 adds the retry policy for ScannerUnavailable (backoff for up to an hour, then fail), routing
to the low-priority `themes_uploads` queue and the daily quarantine cleanup. The task only carries the job id; the
body (store_services.process_upload) switches to the public schema itself and re-checks everything from the job row.
"""
from celery import shared_task

from apps.themes import store_services


@shared_task(name='themes.process_store_upload')
def process_store_upload(job_id):
    store_services.process_upload(job_id)
