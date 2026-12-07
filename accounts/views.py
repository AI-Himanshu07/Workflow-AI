
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.models import User
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password, check_password
from django.contrib import messages
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.core.mail import send_mail
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.urls import reverse

import secrets

from .validators import normalize_phone_number

from .models import (
    UserProfile,
    StudentProfile,
    CompanyProfile,
    Notification,
    Message,
    MessageRecipient,
    Application,
)


# =========================================================
# EMAIL VERIFICATION SETTINGS
# =========================================================

EMAIL_CHANGE_SESSION_KEY = 'pending_email_change'

OTP_EXPIRY_SECONDS = 300
OTP_RESEND_SECONDS = 60
OTP_MAX_ATTEMPTS = 5


def generate_email_otp():
    return str(secrets.randbelow(900000) + 100000)


def check_email_configuration():
    """
    Check whether the Resend API email backend is configured.
    """

    if not getattr(settings, 'RESEND_API_KEY', ''):
        return 'Resend API key is missing from Render environment variables.'

    if 'anymail.backends.resend.EmailBackend' not in settings.EMAIL_BACKEND:
        return (
            'Django is not using the Resend email backend. '
            f'Current backend: {settings.EMAIL_BACKEND}'
        )

    return None


def deliver_otp_email(new_email, otp, subject):
    """
    Send an OTP email through the configured Resend API backend.
    """

    configuration_error = check_email_configuration()

    if configuration_error:
        print(
            'EMAIL CONFIGURATION ERROR:',
            configuration_error,
            flush=True
        )
        return False, configuration_error

    try:
        sent = send_mail(
            subject=subject,
            message=(
                f'Hello,\n\n'
                f'You requested to change your registered email '
                f'address on Workflow AI.\n\n'
                f'Your verification OTP is: {otp}\n\n'
                f'This OTP is valid for 5 minutes.\n'
                f'Do not share this OTP with anyone.\n\n'
                f'If you did not request this change, '
                f'please ignore this email.\n\n'
                f'Thank you,\n'
                f'Workflow AI Team'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[new_email],
            fail_silently=False,
        )

        if sent != 1:
            return False, 'The email provider did not confirm delivery.'

        return True, None

    except Exception as e:
        print('RESEND EMAIL ERROR:', repr(e), flush=True)
        return False, 'Unable to send the email right now. Please try again.'


def send_email_change_otp(request, new_email, role):

    current_time = int(timezone.now().timestamp())

    existing = request.session.get(
        EMAIL_CHANGE_SESSION_KEY
    )

    # Prevent repeated OTP emails within 60 seconds.
    if (
        existing
        and existing.get('email') == new_email
        and current_time - existing.get('sent_at', 0) < OTP_RESEND_SECONDS
    ):
        return False, (
            'Please wait 60 seconds before requesting another OTP.'
        )

    otp = generate_email_otp()

    sent, error = deliver_otp_email(
        new_email,
        otp,
        'Verify Your New Email - Workflow AI'
    )

    if not sent:
        return False, error

    request.session[EMAIL_CHANGE_SESSION_KEY] = {
        'user_id': request.user.id,
        'email': new_email,
        'role': role,
        'otp_hash': make_password(otp),
        'expires_at': current_time + OTP_EXPIRY_SECONDS,
        'sent_at': current_time,
        'attempts': 0,
    }

    request.session.modified = True

    return True, None

def has_active_email_change(request, new_email, role):
    pending = request.session.get(
        EMAIL_CHANGE_SESSION_KEY
    )

    if not pending:
        return False

    return (
        pending.get('user_id') == request.user.id
        and pending.get('email') == new_email
        and pending.get('role') == role
        and pending.get('expires_at', 0)
        > int(timezone.now().timestamp())
    )


def profile_edit_url(role):

    urls = {
        'student': 'student_profile',
        'company': 'company_profile',
        'admin': 'admin_profile',
        'staff': 'staff_profile',
    }

    return reverse(urls[role])


def profile_dashboard_url(role):

    urls = {
        'student': '/student/dashboard/',
        'company': '/company/dashboard/',
        'admin': 'admin_dashboard',
        'staff': 'staff_dashboard',
    }

    destination = urls[role]

    if role in ['admin', 'staff']:
        return reverse(destination)

    return destination


def get_profile_redirect(user):
    """
    Find the correct profile page for the currently logged-in user.
    """

    if user.is_superuser:
        return redirect('admin_profile')

    if user.is_staff:
        return redirect('staff_profile')

    try:
        role = user.userprofile.role

        if role == 'student':
            return redirect('student_profile')

        if role == 'company':
            return redirect('company_profile')

    except UserProfile.DoesNotExist:
        pass

    return redirect('/')


# =========================================================
# REGISTER
# =========================================================

def register(request):

    if request.method == 'POST':

        username = request.POST['username']
        email = request.POST['email']
        password = request.POST['password']
        role = request.POST['role']

        user = User.objects.create_user(
            username=username,
            email=email,
            password=password
        )

        UserProfile.objects.create(
            user=user,
            role=role
        )

        return redirect('/accounts/login/')

    return render(request, 'accounts/register.html')


# =========================================================
# LOGIN
# =========================================================

def login_view(request):

    if request.method == 'POST':

        username = request.POST['username']
        password = request.POST['password']

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is not None:

            login(request, user)

            if user.is_superuser:
                return redirect('admin_dashboard')

            elif user.is_staff:
                return redirect('staff_dashboard')

            try:
                profile = UserProfile.objects.get(user=user)

                if profile.role == 'student':
                    return redirect('/student/dashboard/')

                elif profile.role == 'company':
                    return redirect('/company/dashboard/')

            except UserProfile.DoesNotExist:
                logout(request)

        return render(
            request,
            'accounts/login.html',
            {'error': 'Invalid username or password.'}
        )

    return render(request, 'accounts/login.html')


# =========================================================
# STUDENT PROFILE - EDIT
# =========================================================

@login_required
def student_profile(request):

    profile, created = StudentProfile.objects.get_or_create(
        user=request.user
    )

    email_error = None
    phone_error = None

    if request.method == 'POST':

        new_email = request.POST.get(
            'email', ''
        ).strip().lower()

        phone_value = request.POST.get(
            'phone', ''
        ).strip()

        try:
            validate_email(new_email)

        except ValidationError:
            email_error = 'Please enter a valid email address.'

        if not email_error:

            if User.objects.filter(
                email__iexact=new_email
            ).exclude(
                id=request.user.id
            ).exists():

                email_error = (
                    'This email address is already registered '
                    'with another account.'
                )

        try:
            normalized_phone = normalize_phone_number(
                phone_value
            )

        except ValueError as e:
            phone_error = str(e)

        if email_error or phone_error:

            return render(
                request,
                'accounts/student_profile.html',
                {
                    'profile': profile,
                    'email_error': email_error,
                    'phone_error': phone_error,
                    'email_value': new_email,
                    'phone_value': phone_value,
                }
            )

        # Save existing profile fields.
        profile.full_name = request.POST.get(
            'full_name', ''
        ).strip()

        profile.phone = normalized_phone

        profile.college = request.POST.get(
            'college', ''
        ).strip()

        profile.degree = request.POST.get(
            'degree', ''
        ).strip()

        profile.graduation_year = (
            request.POST.get('graduation_year') or None
        )

        profile.cgpa = request.POST.get('cgpa') or None

        profile.skills = request.POST.get('skills', '')

        profile.projects = request.POST.get('projects', '')

        profile.certifications = request.POST.get(
            'certifications', ''
        )

        profile.save()

        # Verify only when the email has actually changed.
        if new_email != request.user.email.lower():

            # If an active OTP already exists,
            # directly open the verification page.
            if has_active_email_change(
                request,
                new_email,
                'student'
            ):
                return redirect('verify_email_change')

            success, error = send_email_change_otp(
                request,
                new_email,
                'student'
            )

            if not success:
                return render(
                    request,
                    'accounts/student_profile.html',
                    {
                        'profile': profile,
                        'email_error': error,
                        'email_value': new_email,
                        'phone_value': phone_value,
                    }
                )

            return redirect('verify_email_change')

        return redirect('/student/dashboard/')

    return render(
        request,
        'accounts/student_profile.html',
        {
            'profile': profile,
            'email_value': request.user.email,
        }
    )


# =========================================================
# STUDENT PROFILE - VIEW
# =========================================================

@login_required
def student_profile_view(request):

    profile, created = StudentProfile.objects.get_or_create(
        user=request.user
    )

    return render(
        request,
        'accounts/student_profile_view.html',
        {
            'profile': profile,
            'email': request.user.email,
        }
    )


# =========================================================
# STUDENT PROFILE - DELETE
# =========================================================

@login_required
def student_profile_delete(request):

    profile = StudentProfile.objects.get(
        user=request.user
    )

    if request.method == 'POST':

        profile.delete()

        return redirect('/student/dashboard/')

    return render(
        request,
        'accounts/student_profile_delete.html',
        {'profile': profile}
    )

# =========================================================
# COMPANY PROFILE - EDIT
# =========================================================

@login_required
def company_profile(request):

    profile, created = CompanyProfile.objects.get_or_create(
        user=request.user
    )

    email_error = None
    phone_error = None

    if request.method == 'POST':

        new_email = request.POST.get(
            'email', ''
        ).strip().lower()

        phone_value = request.POST.get(
            'contact_phone', ''
        ).strip()

        try:
            validate_email(new_email)

        except ValidationError:
            email_error = (
                'Please enter a valid registered email address.'
            )

        if not email_error:

            if User.objects.filter(
                email__iexact=new_email
            ).exclude(
                id=request.user.id
            ).exists():

                email_error = (
                    'This email address is already registered '
                    'with another account.'
                )

        try:
            normalized_phone = normalize_phone_number(
                phone_value
            )

        except ValueError as e:
            phone_error = str(e)

        if email_error or phone_error:

            return render(
                request,
                'accounts/company_profile.html',
                {
                    'profile': profile,
                    'email_value': new_email,
                    'email_error': email_error,
                    'phone_error': phone_error,
                    'phone_value': phone_value,
                }
            )

        # Save existing company fields.
        profile.company_name = request.POST.get(
            'company_name', ''
        ).strip()

        profile.industry = request.POST.get(
            'industry', ''
        ).strip()

        profile.location = request.POST.get(
            'location', ''
        ).strip()

        profile.website = request.POST.get(
            'website', ''
        ).strip()

        profile.description = request.POST.get(
            'description', ''
        )

        profile.recruiter_name = request.POST.get(
            'recruiter_name', ''
        ).strip()

        profile.contact_email = request.POST.get(
            'contact_email', ''
        ).strip()

        profile.contact_phone = normalized_phone

        profile.save()

        # Verify only when the registered email has changed.
        if new_email != request.user.email.lower():

            # If an active OTP already exists,
            # directly open the verification page.
            if has_active_email_change(
                request,
                new_email,
                'company'
            ):
                return redirect('verify_email_change')

            success, error = send_email_change_otp(
                request,
                new_email,
                'company'
            )

            if not success:
                return render(
                    request,
                    'accounts/company_profile.html',
                    {
                        'profile': profile,
                        'email_value': new_email,
                        'email_error': error,
                        'phone_value': phone_value,
                    }
                )

            return redirect('verify_email_change')

        return redirect('/company/dashboard/')

    return render(
        request,
        'accounts/company_profile.html',
        {
            'profile': profile,
            'email_value': request.user.email,
        }
    )


# =========================================================
# COMPANY PROFILE - VIEW
# =========================================================

@login_required
def company_profile_view(request):

    profile, created = CompanyProfile.objects.get_or_create(
        user=request.user
    )

    return render(
        request,
        'accounts/company_profile_view.html',
        {
            'profile': profile,
            'email': request.user.email,
        }
    )


# =========================================================
# COMPANY PROFILE - DELETE
# =========================================================

@login_required
def company_profile_delete(request):

    profile = CompanyProfile.objects.get(
        user=request.user
    )

    if request.method == 'POST':

        profile.delete()

        return redirect('/company/dashboard/')

    return render(
        request,
        'accounts/company_profile_delete.html',
        {'profile': profile}
    )


# =========================================================
# VERIFY NEW EMAIL ADDRESS
# =========================================================

@login_required
def verify_email_change(request):

    pending = request.session.get(
        EMAIL_CHANGE_SESSION_KEY
    )

    if (
        not pending
        or pending.get('user_id') != request.user.id
    ):
        return get_profile_redirect(request.user)

    role = pending.get('role')

    if role not in ['student', 'company', 'admin', 'staff']:
        request.session.pop(EMAIL_CHANGE_SESSION_KEY, None)
        return redirect('/')

    current_time = int(timezone.now().timestamp())

    error = None
    success_message = None

    if request.method == 'POST':

        action = request.POST.get(
            'action', 'verify'
        )

        # ---------------- RESEND OTP ----------------

        if action == 'resend':

            sent_at = pending.get('sent_at', 0)

            if current_time - sent_at < OTP_RESEND_SECONDS:

                remaining = OTP_RESEND_SECONDS - (
                    current_time - sent_at
                )

                error = (
                    f'Please wait {remaining} seconds '
                    f'before requesting another OTP.'
                )

            else:

                otp = generate_email_otp()

                sent, resend_error = deliver_otp_email(
                    pending['email'],
                    otp,
                    'Your New Workflow AI Verification OTP'
                )

                if sent:

                    pending['otp_hash'] = make_password(otp)

                    pending['expires_at'] = (
                        current_time + OTP_EXPIRY_SECONDS
                    )

                    pending['sent_at'] = current_time
                    pending['attempts'] = 0

                    request.session[
                        EMAIL_CHANGE_SESSION_KEY
                    ] = pending

                    request.session.modified = True

                    success_message = (
                        'A new verification OTP has been sent.'
                    )

                else:
                    error = resend_error

        # ---------------- VERIFY OTP ----------------

        else:

            if current_time > pending.get('expires_at', 0):

                request.session.pop(
                    EMAIL_CHANGE_SESSION_KEY,
                    None
                )

                error = (
                    'Your OTP has expired. '
                    'Please return to your profile and request a new one.'
                )

            elif pending.get('attempts', 0) >= OTP_MAX_ATTEMPTS:

                request.session.pop(
                    EMAIL_CHANGE_SESSION_KEY,
                    None
                )

                error = (
                    'Maximum OTP attempts reached. '
                    'Please request a new OTP from your profile.'
                )

            else:

                entered_otp = request.POST.get(
                    'otp', ''
                ).strip()

                if not entered_otp.isdigit() or len(entered_otp) != 6:

                    error = 'Please enter a valid six-digit OTP.'

                elif not check_password(
                    entered_otp,
                    pending.get('otp_hash', '')
                ):

                    pending['attempts'] = (
                        pending.get('attempts', 0) + 1
                    )

                    request.session[
                        EMAIL_CHANGE_SESSION_KEY
                    ] = pending

                    request.session.modified = True

                    remaining = (
                        OTP_MAX_ATTEMPTS - pending['attempts']
                    )

                    error = (
                        f'Incorrect OTP. {remaining} attempts remaining.'
                    )

                else:

                    new_email = pending['email']

                    # Check again before updating the account.
                    if User.objects.filter(
                        email__iexact=new_email
                    ).exclude(
                        id=request.user.id
                    ).exists():

                        request.session.pop(
                            EMAIL_CHANGE_SESSION_KEY,
                            None
                        )

                        error = (
                            'This email address is already registered '
                            'with another account. Please use another email.'
                        )

                    else:

                        request.user.email = new_email

                        request.user.save(
                            update_fields=['email']
                        )

                        request.session.pop(
                            EMAIL_CHANGE_SESSION_KEY,
                            None
                        )

                        messages.success(
                            request,
                            'Your registered email address has been '
                            'successfully updated and verified.'
                        )

                        return redirect(
                            profile_dashboard_url(role)
                        )

    pending = request.session.get(
        EMAIL_CHANGE_SESSION_KEY
    )

    if not pending:
        return render(
            request,
            'accounts/verify_email_change.html',
            {
                'error': error,
                'email': '',
            }
        )

    return render(
        request,
        'accounts/verify_email_change.html',
        {
            'email': pending['email'],
            'error': error,
            'success_message': success_message,
            'remaining_attempts': (
                OTP_MAX_ATTEMPTS - pending.get('attempts', 0)
            ),
        }
    )


# =========================================================
# NOTIFICATION LIST
# =========================================================

@login_required
def notifications_view(request):

    notifications = Notification.objects.filter(
        user=request.user
    )

    unread_count = notifications.filter(
        is_read=False
    ).count()

    return render(
        request,
        'accounts/notifications.html',
        {
            'notifications': notifications,
            'unread_count': unread_count,
        }
    )


# =========================================================
# MARK SINGLE NOTIFICATION AS READ
# =========================================================

@login_required
@require_POST
def mark_notification_read(request, notification_id):

    notification = get_object_or_404(
        Notification,
        id=notification_id,
        user=request.user
    )

    notification.is_read = True

    notification.save(
        update_fields=['is_read']
    )

    return redirect('notifications')


# =========================================================
# MARK ALL NOTIFICATIONS AS READ
# =========================================================

@login_required
@require_POST
def mark_all_notifications_read(request):

    Notification.objects.filter(
        user=request.user,
        is_read=False
    ).update(is_read=True)

    return redirect('notifications')


# =========================================================
# MESSAGE RECIPIENT PERMISSIONS
# =========================================================

def get_allowed_message_recipients(user):

    """
    Admin:
        Can message all other users.

    Staff:
        Can message students and companies.

    Company:
        Can message students who applied to its jobs.

    Student:
        Cannot send messages.
    """

    if user.is_superuser:

        return User.objects.exclude(
            id=user.id
        ).order_by('username')

    if user.is_staff:

        return User.objects.filter(
            userprofile__role__in=['student', 'company']
        ).exclude(
            id=user.id
        ).distinct().order_by('username')

    try:
        profile = user.userprofile

    except UserProfile.DoesNotExist:
        return User.objects.none()

    if profile.role == 'company':

        applicant_ids = Application.objects.filter(
            job__company__user=user
        ).values_list(
            'student__user_id',
            flat=True
        ).distinct()

        return User.objects.filter(
            id__in=applicant_ids
        ).exclude(
            id=user.id
        ).order_by('username')

    return User.objects.none()


# =========================================================
# MESSAGE HISTORY - RECEIVED + SENT
# =========================================================

@login_required
def message_inbox(request):

    received = MessageRecipient.objects.filter(
        recipient=request.user
    ).select_related(
        'message',
        'message__sender'
    ).order_by('-message__created_at')

    sent = Message.objects.filter(
        sender=request.user
    ).prefetch_related(
        'recipients__recipient'
    ).order_by('-created_at')

    search = request.GET.get('q', '').strip()

    status = request.GET.get('status', '').strip()

    if search:

        received = received.filter(
            Q(message__subject__icontains=search) |
            Q(message__body__icontains=search) |
            Q(message__sender__username__icontains=search)
        )

        sent = sent.filter(
            Q(subject__icontains=search) |
            Q(body__icontains=search) |
            Q(recipients__recipient__username__icontains=search)
        ).distinct()

    if status == 'unread':

        received = received.filter(
            is_read=False
        )

        sent = Message.objects.none()

    elif status == 'read':

        received = received.filter(
            is_read=True
        )

        sent = Message.objects.none()

    unread_count = MessageRecipient.objects.filter(
        recipient=request.user,
        is_read=False
    ).count()

    return render(
        request,
        'accounts/message_inbox.html',
        {
            'received_messages': received,
            'sent_messages': sent,
            'unread_count': unread_count,
            'search': search,
            'status': status,
        }
    )


# =========================================================
# OLD SENT MESSAGES URL - REDIRECT TO HISTORY
# =========================================================

@login_required
def sent_messages(request):

    return redirect('message_inbox')


# =========================================================
# SEND MESSAGE
# =========================================================

@login_required
def send_message(request):

    allowed_recipients = get_allowed_message_recipients(
        request.user
    )

    if not allowed_recipients.exists():

        return render(
            request,
            'accounts/send_message.html',
            {
                'recipients': allowed_recipients,
                'error': (
                    'You currently do not have permission or '
                    'eligible recipients to send messages.'
                ),
            }
        )

    if request.method == 'POST':

        subject = request.POST.get(
            'subject', ''
        ).strip()

        body = request.POST.get(
            'body', ''
        ).strip()

        message_type = request.POST.get(
            'message_type', 'general'
        )

        recipient_ids = request.POST.getlist(
            'recipients'
        )

        valid_types = dict(Message.MESSAGE_TYPES)

        selected_recipients = allowed_recipients.filter(
            id__in=recipient_ids
        ).distinct()

        if not subject or not body:

            return render(
                request,
                'accounts/send_message.html',
                {
                    'recipients': allowed_recipients,
                    'error': 'Subject and message are required.',
                }
            )

        if not recipient_ids or not selected_recipients.exists():

            return render(
                request,
                'accounts/send_message.html',
                {
                    'recipients': allowed_recipients,
                    'error': (
                        'Please select at least one valid recipient.'
                    ),
                }
            )

        if message_type not in valid_types:

            message_type = 'general'

        email_addresses = []

        with transaction.atomic():

            message = Message.objects.create(
                sender=request.user,
                subject=subject,
                body=body,
                message_type=message_type
            )

            for recipient in selected_recipients:

                message_recipient = MessageRecipient.objects.create(
                    message=message,
                    recipient=recipient
                )

                Notification.objects.create(
                    user=recipient,
                    title=f'New message: {subject}',
                    message=(
                        f'You received a new message from '
                        f'{request.user.username}.'
                    ),
                    notification_type=(
                        'interview'
                        if message_type == 'interview'
                        else 'system'
                    ),
                    link=(
                        f'/accounts/messages/'
                        f'{message_recipient.id}/'
                    )
                )

                if message_type == 'interview' and recipient.email:

                    email_addresses.append(recipient.email)

        if message_type == 'interview' and email_addresses:

            send_mail(
                subject=f'Interview Update: {subject}',
                message=(
                    f'Hello,\n\n'
                    f'You have received an interview-related message '
                    f'from {request.user.username}.\n\n'
                    f'{body}\n\n'
                    f'Please log in to Workflow AI to view your message.'
                ),
                from_email=getattr(
                    settings,
                    'DEFAULT_FROM_EMAIL',
                    None
                ),
                recipient_list=email_addresses,
                fail_silently=True,
            )

        return redirect('message_inbox')

    return render(
        request,
        'accounts/send_message.html',
        {
            'recipients': allowed_recipients,
        }
    )


# =========================================================
# VIEW MESSAGE AND MARK IT AS READ
# =========================================================

@login_required
def message_detail(request, recipient_id):

    message_recipient = get_object_or_404(
        MessageRecipient.objects.select_related(
            'message',
            'message__sender',
        ),
        id=recipient_id,
        recipient=request.user
    )

    if not message_recipient.is_read:

        message_recipient.is_read = True

        message_recipient.read_at = timezone.now()

        message_recipient.save(
            update_fields=['is_read', 'read_at']
        )

    return render(
        request,
        'accounts/message_detail.html',
        {
            'message_recipient': message_recipient,
            'message': message_recipient.message,
        }
    )


# =========================================================
# DELETE RECEIVED MESSAGE - DELETE ONLY MY COPY
# =========================================================

@login_required
@require_POST
def delete_received_message(request, recipient_id):

    message_recipient = get_object_or_404(
        MessageRecipient,
        id=recipient_id,
        recipient=request.user
    )

    message_recipient.delete()

    return redirect('message_inbox')


# =========================================================
# ADMIN AND STAFF ACCOUNT PROFILE
# =========================================================

def update_account_profile(request, role):

    if role == 'admin':

        if not request.user.is_superuser:
            raise PermissionDenied

    elif role == 'staff':

        if not request.user.is_staff or request.user.is_superuser:
            raise PermissionDenied

    else:
        raise PermissionDenied

    email_error = None

    if request.method == 'POST':

        new_email = request.POST.get(
            'email', ''
        ).strip().lower()

        first_name = request.POST.get(
            'first_name', ''
        ).strip()

        last_name = request.POST.get(
            'last_name', ''
        ).strip()

        try:
            validate_email(new_email)

        except ValidationError:

            email_error = (
                'Please enter a valid email address.'
            )

        if not email_error:

            if User.objects.filter(
                email__iexact=new_email
            ).exclude(
                id=request.user.id
            ).exists():

                email_error = (
                    'This email is already registered '
                    'with another account.'
                )

        if not email_error:

            # Save name changes without changing registered email.
            request.user.first_name = first_name
            request.user.last_name = last_name

            request.user.save(
                update_fields=[
                    'first_name',
                    'last_name'
                ]
            )

            # Check whether the registered email has changed.
            if new_email != request.user.email.lower():

                # If an active OTP already exists,
                # directly open the verification page.
                if has_active_email_change(
                    request,
                    new_email,
                    role
                ):
                    return redirect('verify_email_change')

                success, error = send_email_change_otp(
                    request,
                    new_email,
                    role
                )

                if not success:
                    email_error = error

                else:
                    return redirect('verify_email_change')

            else:

                if role == 'admin':
                    return redirect('admin_profile')

                return redirect('staff_profile')

    # Display the profile page if validation or OTP sending fails.
    if role == 'admin':

        return render(
            request,
            'accounts/staff_admin_profile.html',
            {
                'email_error': email_error,
            }
        )

    return render(
        request,
        'accounts/staff_admin_profile.html',
        {
            'email_error': email_error,
        }
    )

# =========================================================
# ADMIN PROFILE
# =========================================================

@login_required
def admin_profile(request):

    return update_account_profile(
        request,
        'admin'
    )


# =========================================================
# STAFF PROFILE
# =========================================================

@login_required
def staff_profile(request):

    return update_account_profile(
        request,
        'staff'
    )

 
# =========================================================
# LOGOUT
# =========================================================

def logout_view(request):

    logout(request)

    return redirect('/')
