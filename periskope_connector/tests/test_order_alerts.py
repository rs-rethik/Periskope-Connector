"""A WhatsApp to the deal owner when a Sales Order is made for a deal from WhatsApp (order_alerts.py)."""

import frappe
from frappe.utils import add_days, nowdate

from periskope_connector import numbers, order_alerts, safety
from periskope_connector.tests.test_crm_panel import A
from periskope_connector.tests.test_sales_order import CUSTOMER_NAME, ITEM, SalesOrderCase

IGNORE_TEST_RECORD_DEPENDENCIES = test_ignore = ["Customer", "Item", "Sales Order", "Company"]
OWNER = "order.alert.owner@example.com"
OWNER_MOBILE = "919600044444"


class TestOrderAlerts(SalesOrderCase):
	def setUp(self):
		super().setUp()
		if not frappe.get_meta("Sales Order").has_field(order_alerts.DEAL_FIELD):
			self.skipTest("Sales Order has no CRM Deal field on this site")
		self.company = frappe.db.get_single_value("Global Defaults", "default_company")
		if not self.company:
			self.skipTest("No default company on this site")
		numbers.ensure(A)
		frappe.db.set_single_value("Periskope Settings", order_alerts.SETTING, A)
		frappe.db.set_single_value("Periskope Settings", "test_mode", 1)
		frappe.db.set_single_value("Periskope Settings", "test_allowed_chats", "")
		if not frappe.db.exists("User", OWNER):
			frappe.get_doc(
				{"doctype": "User", "email": OWNER, "first_name": "Alert Owner", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.db.set_value("User", OWNER, "mobile_no", OWNER_MOBILE[2:])  # typed without +91
		self.deal = self._deal(periskope_message=self.message)

	def _deal(self, **values) -> str:
		doc = frappe.get_doc({"doctype": "CRM Deal", "deal_owner": OWNER, **values})
		doc.flags.ignore_mandatory = doc.flags.ignore_links = doc.flags.ignore_validate = True
		return doc.insert(ignore_permissions=True).name

	def _order(self, deal: str | None = None, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"company": self.company,
				"customer": CUSTOMER_NAME,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 7),
				order_alerts.DEAL_FIELD: deal or self.deal,
				"items": [{"item_code": ITEM, "qty": 500, "rate": 245}],
				**values,
			}
		)
		doc.flags.ignore_mandatory = True
		return doc.insert(ignore_permissions=True)

	def _actions(self, order: str) -> list:
		return frappe.get_all(
			"Periskope Agent Action",
			filters={"origin": order_alerts.ORIGIN, "reference_name": order},
			fields=["mode", "chat_id", "message_text", "summary"],
		)

	def test_only_a_new_order_of_a_deal_from_whatsapp_gets_an_alert(self):
		self.assertTrue(order_alerts.wanted(self._order()))
		self.assertFalse(order_alerts.wanted(self._order(self._deal())))  # deal not from WhatsApp
		amended = frappe.get_doc({"doctype": "Sales Order", "amended_from": "SO-OLD"})
		amended.set(order_alerts.DEAL_FIELD, self.deal)
		self.assertFalse(order_alerts.wanted(amended))
		frappe.db.set_single_value("Periskope Settings", order_alerts.SETTING, None)
		self.assertFalse(order_alerts.wanted(self._order()))  # alerts are off

	def test_the_alert_names_the_deal_the_order_and_each_item(self):
		order = self._order()
		order.items[0].commercial_name = "Combed Cotton 30s"
		text = order_alerts.message(order, self.deal)
		for part in (self.deal, order.name, CUSTOMER_NAME, "Combed Cotton 30s", "500"):
			self.assertIn(part, text)
		for field in ("rate", "amount"):
			self.assertIn(order.items[0].get_formatted(field, order), text)
		self.assertIn(order.get_formatted("grand_total"), text)
		order.items[0].commercial_name = None
		self.assertIn("Cotton 30s", order_alerts.message(order, self.deal))  # the item name instead

	def test_the_deal_owner_gets_it_from_the_set_number_test_mode_holds_it(self):
		order = self._order()
		self.assertEqual(order_alerts.send_alert(order.name), f"{OWNER_MOBILE}@c.us")
		[action] = self._actions(order.name)
		self.assertEqual((action.mode, action.chat_id), (safety.DRY_RUN, f"{OWNER_MOBILE}@c.us"))
		self.assertIn(order.name, action.message_text)

	def test_an_owner_without_a_mobile_number_is_logged_not_sent(self):
		frappe.db.set_value("User", OWNER, "mobile_no", None)
		order = self._order()
		self.assertIsNone(order_alerts.send_alert(order.name))
		[action] = self._actions(order.name)
		self.assertEqual(action.mode, "Skipped")
		self.assertIn(OWNER, action.summary)
