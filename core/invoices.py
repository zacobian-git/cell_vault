"""Invoices for plan payments: sequential numbers, the GST split, and the PDF.

Each paid payment gets one invoice. Its number and every detail printed on it (seller, buyer, tax split)
are frozen when it is issued, so changing the billing details later never rewrites an old invoice.
"""
import json
from datetime import datetime, timedelta

from flask import current_app

from core.db import db
from core.plans import GST_RATE, PLANS

STATES = {
    '01': 'Jammu and Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh', '05': 'Uttarakhand',
    '06': 'Haryana', '07': 'Delhi', '08': 'Rajasthan', '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim',
    '12': 'Arunachal Pradesh', '13': 'Nagaland', '14': 'Manipur', '15': 'Mizoram', '16': 'Tripura', '17': 'Meghalaya',
    '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand', '21': 'Odisha', '22': 'Chhattisgarh', '23': 'Madhya Pradesh',
    '24': 'Gujarat', '26': 'Dadra and Nagar Haveli and Daman and Diu', '27': 'Maharashtra', '29': 'Karnataka',
    '30': 'Goa', '31': 'Lakshadweep', '32': 'Kerala', '33': 'Tamil Nadu', '34': 'Puducherry',
    '35': 'Andaman and Nicobar Islands', '36': 'Telangana', '37': 'Andhra Pradesh', '38': 'Ladakh', '97': 'Other Territory',
}
GSTIN_PATTERN = r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'
IST = timedelta(hours=5, minutes=30)


def financial_year(when):
    """Indian financial year (April-March) of a UTC time, e.g. '2026-27'."""
    local = when + IST
    start = local.year if local.month >= 4 else local.year - 1
    return f'{start}-{str(start + 1)[2:]}'


def _next_number(when):
    from models import InvoiceCounter
    year = financial_year(when)
    counter = InvoiceCounter.query.filter_by(year=year).with_for_update().first()
    if counter is None:
        counter = InvoiceCounter(year=year, last=0)
        db.session.add(counter)
        db.session.flush()
    counter.last += 1
    return f"{current_app.config.get('INVOICE_PREFIX') or 'CV'}/{year}/{counter.last:04d}"


def tax_split(currency, tax, seller_state, buyer_state):
    """[(label, amount)] for the invoice. Same state (or unknown): CGST + SGST; other state: IGST."""
    if currency != 'INR' or not tax:
        return []
    if seller_state and buyer_state and buyer_state != seller_state:
        return [(f'IGST @ {GST_RATE}%', tax)]
    cgst = tax // 2
    return [(f'CGST @ {GST_RATE / 2:g}%', cgst), (f'SGST @ {GST_RATE / 2:g}%', tax - cgst)]


def issue_invoice(payment, user):
    """Give a paid payment its invoice number and freeze what the invoice says. The caller commits."""
    if payment.invoice_number:
        return payment.invoice_number
    from models import BillingProfile
    cfg = current_app.config
    profile = BillingProfile.query.filter_by(user_id=user.id).first()
    when = payment.paid_at or datetime.utcnow()
    subtotal = payment.subtotal if payment.subtotal is not None else payment.amount - (payment.tax or 0)
    buyer_state = (profile.state_code if profile else None) or None
    seller = dict(name=cfg.get('GST_SELLER_NAME') or 'Cell Vault', gstin=cfg.get('GST_SELLER_GSTIN'),
                  address=cfg.get('GST_SELLER_ADDRESS'), state=cfg.get('GST_SELLER_STATE'))
    buyer = dict(name=(profile.legal_name if profile and profile.legal_name else None) or user.full_name or user.username,
                 email=user.email, gstin=profile.gstin if profile else None,
                 address=profile.address if profile else None, state=buyer_state,
                 country=(profile.country if profile else None) or ('India' if payment.currency == 'INR' else None))
    data = dict(
        seller=seller, buyer=buyer, sac=cfg.get('GST_SAC') or '998315',
        item=f'Cell Vault {PLANS[payment.plan]["name"]} plan, 1 {payment.period}'
             + (' (renews automatically)' if payment.razorpay_subscription_id else '')
             + (f', {payment.offer.percent}% discount applied' if payment.offer else ''),
        service_from=payment.plan_starts_at.strftime('%d %b %Y') if payment.plan_starts_at else None,
        service_to=payment.plan_ends_at.strftime('%d %b %Y') if payment.plan_ends_at else None,
        currency=payment.currency, subtotal=subtotal, tax=payment.tax or 0, total=payment.amount,
        taxes=tax_split(payment.currency, payment.tax or 0, seller['state'], buyer_state),
        place_of_supply=STATES.get(buyer_state or seller['state'] or '', None),
        tax_invoice=bool(seller['gstin']) and payment.currency == 'INR',
        date=(when + IST).strftime('%d %b %Y'),
        payment_id=payment.razorpay_payment_id, order_id=payment.razorpay_order_id)
    payment.invoice_number = _next_number(when)
    payment.invoice_data = json.dumps(data)
    return payment.invoice_number


def invoice_details(payment):
    return json.loads(payment.invoice_data) if payment.invoice_data else None


def money(currency, minor):
    return f'{currency} {minor / 100:,.2f}'


def _latin(text):
    """The PDF's built-in font covers Latin-1 only."""
    return (text or '').replace('—', '-').replace('–', '-').replace('₹', 'Rs.').encode('latin-1', 'replace').decode('latin-1')


def render_pdf(payment):
    """The invoice as PDF bytes."""
    from fpdf import FPDF

    d = invoice_details(payment)
    pdf = FPDF(format='A4', unit='mm')
    pdf.set_auto_page_break(True, margin=18)
    pdf.set_margins(18, 18, 18)
    pdf.add_page()
    pdf.set_title(_latin(f'Invoice {payment.invoice_number}'))
    w = pdf.w - 36
    ink, grey = (21, 25, 30), (110, 115, 120)

    def text(s, size=9.5, style='', color=ink, h=5, align='L', width=0):
        pdf.set_font('Helvetica', style, size)
        pdf.set_text_color(*color)
        pdf.multi_cell(width or w, h, _latin(s), align=align, new_x='LMARGIN' if not width else 'RIGHT', new_y='NEXT' if not width else 'TOP')

    # Header
    pdf.set_font('Helvetica', 'B', 18)
    pdf.set_text_color(*ink)
    pdf.cell(w / 2, 9, 'TAX INVOICE' if d['tax_invoice'] else 'INVOICE')
    pdf.set_font('Helvetica', '', 9.5)
    pdf.cell(w / 2, 9, _latin(f'No. {payment.invoice_number}'), align='R', new_x='LMARGIN', new_y='NEXT')
    pdf.set_text_color(*grey)
    pdf.cell(w, 5, _latin(f'Date {d["date"]}'), align='R', new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)

    # Seller and buyer side by side
    top = pdf.get_y()
    half = w / 2 - 4
    s, b = d['seller'], d['buyer']
    seller_lines = [s['name'], s.get('address') or '', f"GSTIN: {s['gstin']}" if s.get('gstin') else '',
                    f"State: {STATES.get(s.get('state') or '', '')} ({s['state']})" if s.get('state') else '']
    buyer_lines = [b['name'], b.get('email') or '', b.get('address') or '',
                   f"GSTIN: {b['gstin']}" if b.get('gstin') else '',
                   f"State: {STATES.get(b.get('state') or '', '')} ({b['state']})" if b.get('state') else (b.get('country') or '')]
    for x, title, lines in ((18, 'FROM', seller_lines), (18 + half + 8, 'BILL TO', buyer_lines)):
        pdf.set_xy(x, top)
        pdf.set_font('Helvetica', 'B', 7.5)
        pdf.set_text_color(*grey)
        pdf.cell(half, 5, title, new_x='LEFT', new_y='NEXT')
        for i, line in enumerate(l for l in lines if l):
            pdf.set_x(x)
            pdf.set_font('Helvetica', 'B' if i == 0 else '', 10 if i == 0 else 9)
            pdf.set_text_color(*ink)
            pdf.multi_cell(half, 5, _latin(line), new_x='LEFT', new_y='NEXT')
    pdf.set_y(max(pdf.get_y(), top + 34))
    if d.get('place_of_supply') and d['currency'] == 'INR':
        text(f"Place of supply: {d['place_of_supply']}", size=9, color=grey)
    pdf.ln(4)

    # Line items
    cols = [w - 72, 26, 46]
    pdf.set_fill_color(240, 237, 228)
    pdf.set_font('Helvetica', 'B', 8.5)
    pdf.set_text_color(*ink)
    for label, cw, align in zip(('Description', 'SAC', 'Amount'), cols, ('L', 'C', 'R')):
        pdf.cell(cw, 8, label, border='B', align=align, fill=True)
    pdf.ln()
    pdf.set_font('Helvetica', '', 9.5)
    desc = d['item'] + (f"\nService period: {d['service_from']} to {d['service_to']}" if d.get('service_from') else '')
    y = pdf.get_y()
    pdf.multi_cell(cols[0], 5.5, _latin(desc), new_x='RIGHT', new_y='TOP')
    row_h = pdf.get_y() - y if pdf.get_y() > y else 11
    pdf.set_xy(18 + cols[0], y)
    pdf.cell(cols[1], 5.5, d['sac'] if d['currency'] == 'INR' else '', align='C')
    pdf.cell(cols[2], 5.5, money(d['currency'], d['subtotal']), align='R')
    pdf.set_y(y + max(row_h, 11) + 2)
    pdf.set_draw_color(200, 195, 185)
    pdf.line(18, pdf.get_y(), 18 + w, pdf.get_y())
    pdf.ln(3)

    def total_row(label, amount, bold=False):
        pdf.set_font('Helvetica', 'B' if bold else '', 10.5 if bold else 9.5)
        pdf.set_x(18 + w - 100)
        pdf.cell(54, 6.5, _latin(label), align='R')
        pdf.cell(46, 6.5, money(d['currency'], amount), align='R', new_x='LMARGIN', new_y='NEXT')

    total_row('Taxable value' if d['taxes'] else 'Subtotal', d['subtotal'])
    for label, amount in d['taxes']:
        total_row(label, amount)
    pdf.set_x(18 + w - 100)
    pdf.line(18 + w - 100, pdf.get_y() + 1, 18 + w, pdf.get_y() + 1)
    pdf.ln(2)
    total_row('Total paid', d['total'], bold=True)
    pdf.ln(8)

    notes = [f"Paid online via Razorpay. Payment ID {d.get('payment_id') or '-'}, order {d.get('order_id') or '-'}."]
    if d['currency'] != 'INR':
        notes.append('Export of services: no GST charged.')
    elif not d['tax_invoice']:
        notes.append('This is not a tax invoice: the seller has not entered a GSTIN.')
    notes.append('This is a computer-generated invoice and needs no signature.')
    for n in notes:
        text(n, size=8.5, color=grey, h=4.5)
    return bytes(pdf.output())
