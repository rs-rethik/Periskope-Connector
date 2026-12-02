"""A WhatsApp to the deal owner when a Sales Order is made for a deal from WhatsApp.

A deal from WhatsApp is one made with "Create deal" in the inbox (CRM Deal.periskope_message). When a
Sales Order is first saved for such a deal (Sales Order.custom_crm_deal), the deal owner gets one
WhatsApp with the deal number, the Sales Order number and each item's commercial name, quantity,
rate and amount, and the order total.

- It goes from the number in Periskope Settings > "Send Sales Order Alerts From". Empty: none is sent.
- It goes to the deal owner's mobile number (User > Mobile No). No number: it is logged as Skipped.
- An amended order (a cancelled order made again) does not send it again.
- Test mode applies (safety.py): the send is a dry run unless the number is on the allow list.
Every attempt is a Periskope Agent Action row with origin ORIGIN.
"""

import frappe
from frappe import _

from periskope_connector import safety
from periskope_connector.linking import with_country_code
from periskope_connector.outbound import send

ORIGIN = "Sales Order Alert"
SETTING = "order_alert_number"
DEAL_FIELD = "custom_crm_deal"  # the Sales Order's deal (a custom field on the site)
NAME_FIELD = "commercial_name"  # the item's commercial name on Sales Order Item, where the site has it


def on_insert(doc, method=None):
	"""Sales Order after_insert: queue the alert when the order is for a deal from WhatsApp."""
	if not wanted(doc):
		return
	frappe.enqueue(
		"periskope_connector.order_alerts.send_alert",
		order=doc.name,
		queue="short",
		enqueue_after_commit=True,
	)


def wanted(doc) -> bool:
	"""Whether this new Sales Order gets an alert: alerts are on, it is not an amendment, and its deal
	was made from a WhatsApp message."""
	if doc.get("amended_from") or not frappe.db.get_single_value("Periskope Settings", SETTING):
		return False
	deal = doc.get(DEAL_FIELD)
	if not deal or not frappe.get_meta("CRM Deal").has_field("periskope_message"):
		return False
	return bool(frappe.db.get_value("CRM Deal", deal, "periskope_message"))


def send_alert(order: str) -> str | None:
	"""Background job: send the alert of one Sales Order. Returns the chat it went to, or None."""
	try:
		return _send_alert(order)
	except Exception:
		# a job: an error is not rolled back by itself
		frappe.db.rollback()
		frappe.log_error(title=f"Periskope: Sales Order alert for {order} failed")
		return None


def _send_alert(order: str) -> str | None:
	sender = frappe.db.get_single_value("Periskope Settings", SETTING)
	doc = frappe.get_doc("Sales Order", order) if frappe.db.exists("Sales Order", order) else None
	deal = doc.get(DEAL_FIELD) if doc else None
	if not sender or not deal:
		return None
	owner = frappe.db.get_value("CRM Deal", deal, "deal_owner")
	number = with_country_code(frappe.db.get_value("User", owner, "mobile_no")) if owner else ""
	where = {"reference_doctype": "Sales Order", "reference_name": order}
	if not number:
		safety.log(
			"Send Message",
			"Skipped",
			_("No Sales Order alert: the deal owner {0} has no mobile number").format(owner or "-"),
			origin=ORIGIN,
			**where,
		)
		return None
	chat_id = f"{number}@c.us"
	try:
		send(chat_id, message(doc, deal), sender, origin=ORIGIN, **where)
	except safety.SendNotAllowed:
		pass  # test mode: logged as a dry run by outbound.send
	except Exception:
		# outbound.send logged the failed send; no rollback, so that row is kept (nothing else is written)
		frappe.log_error(title=f"Periskope: Sales Order alert for {order} not sent")
		return None
	return chat_id


def message(doc, deal: str) -> str:
	"""The alert's text: deal, order, customer, one line per item and the total."""
	lines = [
		_("*New Sales Order for your WhatsApp deal*"),
		_("Deal: {0}").format(deal),
		_("Sales Order: {0}").format(doc.name),
		_("Customer: {0}").format(doc.customer_name or doc.customer),
		"",
	]
	for i, row in enumerate(doc.items, 1):
		name = row.get(NAME_FIELD) or row.item_name or row.item_code
		quantity = f"{row.get_formatted('qty')} {row.uom or ''}".strip()
		lines.append(
			_("{0}. {1}: {2} x {3} = {4}").format(
				i, name, quantity, row.get_formatted("rate", doc), row.get_formatted("amount", doc)
			)
		)
	lines += ["", _("Total: {0}").format(doc.get_formatted("grand_total"))]
	return "\n".join(lines)
