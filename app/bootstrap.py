"""Start the invoice app with SMTP or Microsoft Graph invoice delivery."""
import logging
import os
import re
import runpy
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate,make_msgid

import invoice_mail
import microsoft_graph
import mail_diagnostics as diagnostics
import user_accounts
import smtplib,ssl
from html import escape

_original_config = invoice_mail.config
_original_status = invoice_mail.configuration_status
_original_deliver = invoice_mail.deliver


def _provider():
    return os.getenv("EMAIL_PROVIDER", "smtp").strip().lower()


def config():
    provider = _provider()
    if provider == "smtp":
        return _original_config()
    if provider != "microsoft_graph":
        raise ValueError("EMAIL_PROVIDER must be smtp or microsoft_graph.")

    identifier = microsoft_graph.client_id()
    identity = microsoft_graph.connection_info(identifier)
    sender = os.getenv("MICROSOFT_SENDER", "").strip() or (identity["username"] if identity else "")
    try:
        sender = invoice_mail.address(sender)
    except ValueError:
        raise ValueError("Connect a Microsoft account in Settings to enable invoice email.") from None
    if identity and sender.casefold()!=identity["username"].casefold():
        raise ValueError("The connected mailbox differs from MICROSOFT_SENDER. Reconnect the intended mailbox in Settings.")
    return {"provider":"microsoft_graph","client_id":identifier,"sender":sender}


def configuration_status():
    if _provider() == "smtp":
        return _original_status()
    try:
        options = config()
        identity = microsoft_graph.connection_info(options["client_id"])
        connected = identity is not None
        return {
            "configured": connected,
            "message": (
                "Microsoft Graph connected as " + identity["username"] + ". Invoice email is ready."
                if connected
                else "Microsoft Graph configured but not connected. "
                     "Connect Microsoft account in Settings."
            ),
        }
    except (ValueError, RuntimeError) as error:
        return {"configured": False, "message": str(error)}


def deliver(job, pdf, number, settings):
    if _provider() == "smtp":
        return _original_deliver(job, pdf, number, settings)

    try:
        options = config()
    except ValueError as error:
        raise invoice_mail.DeliveryError(str(error),category="configuration") from None

    recipient = invoice_mail.address(job["recipient"])
    message = invoice_mail.message_for(job,pdf,number,settings,options["sender"])

    try:
        connected = microsoft_graph.access_token(options["client_id"]) is not None
    except Exception:
        raise invoice_mail.DeliveryError("Microsoft authorisation could not be refreshed. Reconnect in Settings; no email was submitted.",category="authentication") from None
    if not connected:
        raise invoice_mail.DeliveryError("Microsoft account needs reconnecting in Settings; no email was submitted.",category="authentication")

    logging.info(
        "Invoice Microsoft Graph: submitting invoice=%s attempt=%s",
        number,
        job.get("attempt_ref","legacy"),
    )
    try:
        status = microsoft_graph.send_mime(
            options["client_id"],
            message.as_bytes(),
            diagnostics=job.setdefault("diagnostics",{}),
        )
    except microsoft_graph.GraphNotConnected:
        raise invoice_mail.DeliveryError("Microsoft account needs reconnecting in Settings; no email was submitted.",category="authentication") from None
    except microsoft_graph.GraphRejected as error:
        code=error.status
        category=diagnostics.http_category(code) if type(code) is int else 'rejected'
        logging.error('Invoice Microsoft Graph rejected invoice=%s attempt=%s code=%s category=%s',number,job.get('attempt_ref','legacy'),code,category)
        raise invoice_mail.DeliveryError('Microsoft rejected the email request. '+diagnostics.guidance(category),category=category) from None
    except Exception:
        logging.error("Invoice Microsoft Graph submission became uncertain for invoice %s", number)
        raise invoice_mail.DeliveryError(
            "Delivery is uncertain. Check Sent Items or the recipient inbox before retrying.",
            True,category="interrupted",
        ) from None

    if status != 202:
        raise invoice_mail.DeliveryError(
            "Microsoft Graph did not accept the message (HTTP %s)." % status,category=diagnostics.http_category(status)
        )

    logging.info(
        "Invoice Microsoft Graph: accepted invoice %s for delivery",
        number,
    )


def deliver_account_message(recipient,link,purpose):
    options=config();message=EmailMessage(policy=SMTP);message['Date']=formatdate(localtime=False);message['Message-ID']=make_msgid()
    message['From']=options['sender'];message['To']=invoice_mail.address(recipient)
    message['Subject']='Set your invoice app password' if purpose=='invite' else 'Reset your invoice app password'
    text='Use this private link to choose your invoice app password. It expires in 30 minutes and can be used once. If you did not request this, you can ignore it.\n\n'+link
    # Base64 text parts keep long private URLs intact through mail conversion.
    message.set_content(text,cte='base64');message.add_alternative('<p>Use the link below to choose your invoice app password. It expires in 30 minutes and can be used once.</p><p><a href="'+escape(link,quote=True)+'">Choose password</a></p><p>If you did not request this, you can ignore it.</p>',subtype='html',cte='base64')
    if _provider()=='microsoft_graph':
        if microsoft_graph.send_mime(options['client_id'],message.as_bytes())!=202:raise ValueError('Account email was not accepted.')
        return
    server=None
    try:
        if options['security']=='ssl':server=smtplib.SMTP_SSL(options['host'],options['port'],timeout=10,context=ssl.create_default_context())
        else:
            server=smtplib.SMTP(options['host'],options['port'],timeout=10);server.ehlo();server.starttls(context=ssl.create_default_context());server.ehlo()
        if options['username']:server.login(options['username'],options['password'])
        if server.send_message(message,from_addr=options['sender'],to_addrs=[recipient]):raise ValueError('Account email recipient rejected.')
    finally:
        if server:
            try:server.quit()
            except Exception:server.close()


def install():
    user_accounts.send_notice=deliver_account_message
    invoice_mail.config = config
    invoice_mail.configuration_status = configuration_status
    invoice_mail.deliver = deliver


if __name__ == "__main__":
    install()
    runpy.run_module("app", run_name="__main__")
