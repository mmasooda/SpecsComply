"""Email notification service using Gmail SMTP."""
from __future__ import annotations

import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger(__name__)

SMTP_HOST = os.getenv('SMTP_HOST', 'smtp.gmail.com')
SMTP_PORT = int(os.getenv('SMTP_PORT', '587'))
SMTP_USER = os.getenv('SMTP_USER', '')  # Gmail address
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', '')  # Gmail app password
ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', 'mmasooda@gmail.com')
APP_URL = os.getenv('APP_URL', 'http://localhost:8080')


def send_email(to_email: str, subject: str, html_body: str) -> bool:
    """Send email via Gmail SMTP. Returns True on success."""
    if not SMTP_USER or not SMTP_PASSWORD:
        logger.warning('SMTP not configured (SMTP_USER/SMTP_PASSWORD). Email not sent to %s: %s', to_email, subject)
        return False

    try:
        msg = MIMEMultipart('alternative')
        msg['From'] = f'Simplex Compliance <{SMTP_USER}>'
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(html_body, 'html'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)

        logger.info('Email sent to %s: %s', to_email, subject)
        return True
    except Exception as exc:
        logger.error('Email failed to %s: %s', to_email, exc)
        return False


def notify_admin_new_user(user_email: str, user_name: str, org_name: str, user_id: str):
    """Notify super-admin about new user registration pending approval."""
    subject = f'[Simplex Compliance] New User Registration: {user_name}'
    body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
        <div style="background: #1a365d; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
            <h2 style="margin:0;">New User Registration</h2>
        </div>
        <div style="padding: 20px; border: 1px solid #e5e7eb; border-radius: 0 0 8px 8px;">
            <p>A new user has registered and is awaiting your approval:</p>
            <table style="width:100%; border-collapse: collapse;">
                <tr><td style="padding:8px; font-weight:bold; width:120px;">Name:</td><td style="padding:8px;">{user_name}</td></tr>
                <tr><td style="padding:8px; font-weight:bold;">Email:</td><td style="padding:8px;">{user_email}</td></tr>
                <tr><td style="padding:8px; font-weight:bold;">Company:</td><td style="padding:8px;">{org_name}</td></tr>
            </table>
            <div style="margin-top: 20px;">
                <a href="{APP_URL}"
                   style="background: #2563eb; color: white; padding: 10px 24px; border-radius: 4px; text-decoration: none; font-weight: bold;">
                    Review in Admin Dashboard
                </a>
            </div>
            <p style="color: #6b7280; font-size: 0.85rem; margin-top: 20px;">
                Login as Super Admin to approve or reject this registration.
            </p>
        </div>
    </div>"""
    send_email(ADMIN_EMAIL, subject, body)


def notify_user_approved(user_email: str, user_name: str):
    """Notify user that their registration has been approved."""
    subject = f'[Simplex Compliance] Your Account Has Been Approved'
    body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
        <div style="background: #059669; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
            <h2 style="margin:0;">Account Approved!</h2>
        </div>
        <div style="padding: 20px; border: 1px solid #e5e7eb; border-radius: 0 0 8px 8px;">
            <p>Hello {user_name},</p>
            <p>Your account has been approved. You can now login and start using the Simplex Compliance Engine.</p>
            <div style="margin-top: 20px;">
                <a href="{APP_URL}"
                   style="background: #059669; color: white; padding: 10px 24px; border-radius: 4px; text-decoration: none; font-weight: bold;">
                    Login Now
                </a>
            </div>
        </div>
    </div>"""
    send_email(user_email, subject, body)


def notify_user_rejected(user_email: str, user_name: str, reason: str = ''):
    """Notify user that their registration has been rejected."""
    subject = f'[Simplex Compliance] Registration Not Approved'
    reason_text = f'<p><strong>Reason:</strong> {reason}</p>' if reason else ''
    body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
        <div style="background: #dc2626; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
            <h2 style="margin:0;">Registration Not Approved</h2>
        </div>
        <div style="padding: 20px; border: 1px solid #e5e7eb; border-radius: 0 0 8px 8px;">
            <p>Hello {user_name},</p>
            <p>Your registration request has not been approved at this time.</p>
            {reason_text}
            <p>Please contact the administrator for more information.</p>
        </div>
    </div>"""
    send_email(user_email, subject, body)
