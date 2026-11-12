"""Test data for a throwaway site. NEVER run these tests on a real site: they create users,
companies and documents, and change WALL-E Settings."""
import frappe

SALES = "wall.sales@example.com"
NONE = "wall.none@example.com"
OTHER = "wall.other@example.com"
ALLROLES = "wall.all@example.com"
CO_A, CO_B = "Wall A Ltd", "Wall B Ltd"
CUSTOMER, ITEM = "Wall Customer", "WALL-ITEM"


def _user(email, roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0, "enabled": 1}).insert(ignore_permissions=True)
	frappe.get_doc("User", email).add_roles(*roles)


def _company(name, abbr):
	if not frappe.db.exists("Company", name):
		frappe.get_doc({"doctype": "Company", "company_name": name, "abbr": abbr, "default_currency": "USD", "country": "United States", "chart_of_accounts": "Standard"}).insert(ignore_permissions=True)


def _quotation(company, rate):
	doc = frappe.get_doc(
		{
			"doctype": "Quotation",
			"company": company,
			"quotation_to": "Customer",
			"party_name": CUSTOMER,
			"transaction_date": frappe.utils.nowdate(),
			"valid_till": frappe.utils.add_days(frappe.utils.nowdate(), 30),
			"order_type": "Sales",
			"currency": "USD",
			"conversion_rate": 1,
			"selling_price_list": "Standard Selling",
			"price_list_currency": "USD",
			"plc_conversion_rate": 1,
			"items": [{"item_code": ITEM, "qty": 2, "rate": rate, "uom": "Nos"}],
		}
	).insert(ignore_permissions=True)
	doc.flags.ignore_permissions = True
	doc.submit()
	return doc.name


def setup(erpnext=True):
	if not frappe.conf.get("allow_tests"):
		raise SystemExit("These tests change users, companies and settings. They only run on a site with allow_tests set.")
	frappe.set_user("Administrator")
	frappe.local.flags.mute_emails = True
	_user(NONE, ["WALL-E User"])
	roles = [r for r in frappe.get_all("Role", pluck="name", filters={"disabled": 0}) if r not in ("Administrator", "Guest", "All", "Desk User")]
	_user(ALLROLES, roles)
	if erpnext:
		_user(SALES, ["WALL-E User", "Sales User"])
		_user(OTHER, ["WALL-E User", "Sales User"])
		if not frappe.db.exists("Fiscal Year", {"year": str(frappe.utils.getdate().year)}):
			y = frappe.utils.getdate().year
			frappe.get_doc({"doctype": "Fiscal Year", "year": str(y), "year_start_date": f"{y}-01-01", "year_end_date": f"{y}-12-31"}).insert(ignore_permissions=True)
		_company(CO_A, "WLA")
		_company(CO_B, "WLB")
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({"doctype": "Customer", "customer_name": CUSTOMER, "customer_type": "Company"}).insert(ignore_permissions=True)
		if not frappe.db.exists("Item", ITEM):
			frappe.get_doc({"doctype": "Item", "item_code": ITEM, "item_name": "Wall Item", "item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"), "stock_uom": "Nos", "is_stock_item": 0}).insert(ignore_permissions=True)
		if not frappe.db.exists("Price List", "Standard Selling"):
			frappe.get_doc({"doctype": "Price List", "price_list_name": "Standard Selling", "currency": "USD", "selling": 1, "enabled": 1}).insert(ignore_permissions=True)
		if not frappe.db.count("Quotation", {"company": CO_A}):
			_quotation(CO_A, 100)
			_quotation(CO_B, 7000)
		if not frappe.db.exists("User Permission", {"user": SALES, "allow": "Company", "for_value": CO_A}):
			frappe.get_doc({"doctype": "User Permission", "user": SALES, "allow": "Company", "for_value": CO_A, "apply_to_all_doctypes": 1}).insert(ignore_permissions=True)
	cfg = frappe.get_single("WALL-E Settings")
	cfg.enabled = 1
	cfg.write_mode = "All records"
	cfg.api_key = "test-key"
	cfg.monthly_token_cap_per_user = 0
	cfg.max_concurrent_turns = 50
	cfg.blocked_modules = []
	cfg.blocked_doctypes = []
	cfg.flags.ignore_permissions = True
	cfg.save()
	frappe.db.commit()
	frappe.clear_cache()
