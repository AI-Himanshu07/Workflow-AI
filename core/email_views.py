
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.mail import send_mail
from django.views.decorators.http import require_http_methods

from accounts.models import Application, Job, CompanyProfile
from .views import company_access_required


@company_access_required
@require_http_methods(["GET", "POST"])
def company_email_center(request):
    company = get_object_or_404(
        CompanyProfile,
        user=request.user
    )

    jobs = Job.objects.filter(
        company=company
    ).order_by("-created_at")

    selected_job = None
    applications = Application.objects.none()
    preselected_application_id = None

    if request.method == "GET":
        job_id = request.GET.get("job")
        application_id = request.GET.get("application")

        if application_id:
            selected_application = get_object_or_404(
                Application,
                id=application_id,
                job__company=company
            )
            job_id = selected_application.job_id
            preselected_application_id = selected_application.id

        if job_id:
            selected_job = get_object_or_404(
                Job,
                id=job_id,
                company=company
            )

            applications = Application.objects.filter(
                job=selected_job
            ).select_related(
                "student",
                "student__user",
                "job"
            ).order_by("-applied_at")

            if preselected_application_id:
                for application in applications:
                    application.is_preselected = (
                        application.id == preselected_application_id
                    )

    if request.method == "POST":
        job_id = request.POST.get("job_id", "").strip()
        application_ids = request.POST.getlist("application_ids")

        subject = request.POST.get("subject", "").strip()
        email_body = request.POST.get("email_body", "").strip()
        email_type = request.POST.get("email_type", "custom").strip()

        interview_date = request.POST.get(
            "interview_date", ""
        ).strip()
        interview_time = request.POST.get(
            "interview_time", ""
        ).strip()
        interview_mode = request.POST.get(
            "interview_mode", ""
        ).strip()
        meeting_details = request.POST.get(
            "meeting_details", ""
        ).strip()

        allowed_types = [
            "interview",
            "selection",
            "rejection",
            "custom",
        ]

        if email_type not in allowed_types:
            messages.error(request, "Invalid email category.")
            return redirect("company_email_center")

        if not job_id:
            messages.error(request, "Please select a job.")
            return redirect("company_email_center")

        selected_job = get_object_or_404(
            Job,
            id=job_id,
            company=company
        )

        if not application_ids:
            messages.error(
                request,
                "Please select at least one applicant."
            )
            return redirect(
                f"/company/emails/?job={selected_job.id}"
            )

        if len(application_ids) > 50:
            messages.error(
                request,
                "You can send an email to a maximum of 50 applicants at once."
            )
            return redirect(
                f"/company/emails/?job={selected_job.id}"
            )

        if not subject or not email_body:
            messages.error(
                request,
                "Please enter both the email subject and message."
            )
            return redirect(
                f"/company/emails/?job={selected_job.id}"
            )

        if email_type == "interview":
            if not all([
                interview_date,
                interview_time,
                interview_mode in ["online", "offline"],
                meeting_details,
            ]):
                messages.error(
                    request,
                    "Please provide the interview date, time, mode and meeting details."
                )
                return redirect(
                    f"/company/emails/?job={selected_job.id}"
                )

        # Re-check ownership on the server for every selected applicant.
        # Never trust applicant IDs submitted by the browser.
        valid_applications = list(
            Application.objects.filter(
                id__in=application_ids,
                job=selected_job,
                job__company=company
            ).select_related(
                "student",
                "student__user",
                "job"
            )
        )

        if len(valid_applications) != len(set(application_ids)):
            messages.error(
                request,
                "One or more selected applicants are invalid or do not belong to your company."
            )
            return redirect(
                f"/company/emails/?job={selected_job.id}"
            )

        interview_section = ""

        if email_type == "interview":
            interview_section = (
                "\n\nInterview Details\n"
                "-----------------\n"
                f"Date: {interview_date}\n"
                f"Time: {interview_time}\n"
                f"Mode: {interview_mode.title()}\n"
                f"Meeting link / location: {meeting_details}\n"
            )

        sent_count = 0
        failed_count = 0
        failed_names = []

        for application in valid_applications:
            student = application.student
            recipient = student.user.email.strip()

            if not recipient:
                failed_count += 1
                failed_names.append(
                    student.full_name or student.user.username
                )
                continue

            student_name = (
                student.full_name
                or student.user.get_full_name()
                or student.user.username
            )

            personalized_body = (
                f"Hello {student_name},\n\n"
                f"{email_body}\n"
                f"{interview_section}\n\n"
                f"Regards,\n"
                f"{company.company_name or company.user.username}"
            )

            try:
                delivered = send_mail(
                    subject=subject,
                    message=personalized_body,
                    from_email=None,
                    recipient_list=[recipient],
                    fail_silently=False,
                )

                if delivered == 1:
                    sent_count += 1
                else:
                    failed_count += 1
                    failed_names.append(student_name)

            except Exception:
                failed_count += 1
                failed_names.append(student_name)

        if sent_count:
            messages.success(
                request,
                f"Email successfully handed to the email server for {sent_count} applicant(s)."
            )

        if failed_count:
            messages.warning(
                request,
                f"Delivery could not be completed for {failed_count} applicant(s): "
                + ", ".join(failed_names)
            )

        return redirect(
            f"/company/emails/?job={selected_job.id}"
        )

    return render(
        request,
        "core/email_center.html",
        {
            "jobs": jobs,
            "selected_job": selected_job,
            "applications": applications,
            "preselected_application_id": preselected_application_id,
        }
    )
