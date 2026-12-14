import frappe
from frappe import _


def onload(doc, method=None):
	"""Counts the form needs to decide which buttons to show."""
	if doc.docstatus == 1:
		doc.set_onload("draft_slips", len(doc.get_sal_slip_list(ss_status=0)))
		doc.set_onload("slips_without_je", len(doc.get_sal_slip_list(ss_status=1)))


def skip_accrual_jv_entry(submitted_salary_slips):
	pass


@frappe.whitelist(methods=["POST"])
def submit_salary_slips(payroll_entry: str):
	doc = frappe.get_doc("Payroll Entry", payroll_entry)
	# set on this instance only, so it composes with other apps' Payroll Entry classes.
	# Must stay a module-level function: HRMS pickles the doc to queue more than 30 slips.
	doc.make_accrual_jv_entry = skip_accrual_jv_entry
	doc.submit_salary_slips()


@frappe.whitelist(methods=["POST"])
def create_journal_entry(payroll_entry: str) -> str:
	# shortcut: runs inside the request, move to a background job if large payrolls hit the HTTP timeout
	doc = frappe.get_doc("Payroll Entry", payroll_entry, for_update=True)
	doc.check_permission("write")

	slips = doc.get_sal_slip_list(ss_status=1, as_dict=True)
	# locking read: a second click that waited on the first one sees the slips it has just linked
	if not slips or frappe.db.get_value(
		"Salary Slip",
		{"name": ["in", [d.name for d in slips]], "journal_entry": ["is", "set"]},
		for_update=True,
	):
		frappe.throw(_("There are no submitted Salary Slips without a Journal Entry"))

	doc.make_accrual_jv_entry(slips)

	journal_entry = frappe.db.get_value("Salary Slip", slips[0].name, "journal_entry")
	if not journal_entry:
		frappe.throw(_("The Salary Slips have no amounts to post in a Journal Entry"))
	return journal_entry
