from functools import partial

import erpnext
import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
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


def make_journal_entry_with_accruals(doc, make_journal_entry, slips, accounts, currencies, *args, **kwargs):
	"""Adds a balanced debit and credit for each accrual component set in Payroll Settings."""
	company_currency = erpnext.get_company_currency(doc.company)
	dimensions = get_accounting_dimensions() or []
	precision = frappe.get_precision("Journal Entry Account", "debit_in_account_currency")

	for (debit_account, credit_account, cost_center), amount in get_accruals(doc, slips).items():
		for account, entry_type in ((debit_account, "debit"), (credit_account, "credit")):
			doc.get_accounting_entries_and_payable_amount(
				account,
				cost_center,
				amount,
				currencies,
				company_currency,
				0,
				dimensions,
				precision,
				entry_type=entry_type,
				accounts=accounts,
			)

	return make_journal_entry(accounts, currencies, *args, **kwargs)


def get_accrual_components():
	return {
		row.counterpart_component: row.accrual_component
		for row in frappe.get_cached_doc("Payroll Settings").get("accrual_components") or []
	}


def exclude_counterparts_from_hrms_entries(slips):
	"""Otherwise HRMS posts the counterpart on its own, and takes it off (or adds it to) the bank entry."""
	if components := list(get_accrual_components()):
		frappe.db.set_value(
			"Salary Detail",
			{
				"parent": ["in", [d.name for d in slips]],
				"salary_component": ["in", components],
				"do_not_include_in_total": 1,
			},
			"do_not_include_in_accounts",
			1,
			update_modified=False,
		)


def get_accruals(doc, slips):
	accrual_components = get_accrual_components()
	if not accrual_components:
		return {}

	slip = frappe.qb.DocType("Salary Slip")
	detail = frappe.qb.DocType("Salary Detail")
	rows = (
		frappe.qb.from_(slip)
		.join(detail)
		.on(slip.name == detail.parent)
		.select(
			slip.employee,
			slip.salary_structure,
			detail.salary_component,
			detail.amount,
			detail.parentfield,
		)
		.where(
			slip.name.isin([d.name for d in slips])
			& detail.salary_component.isin(list(accrual_components))
			& detail.parentfield.isin(["earnings", "deductions"])
			& (detail.do_not_include_in_total == 1)
		)
	).run(as_dict=True)

	accruals = {}
	for row in rows:
		debit_account = doc.get_salary_component_account(row.salary_component)
		credit_account = doc.get_salary_component_account(accrual_components[row.salary_component])
		if row.parentfield == "deductions":
			debit_account, credit_account = credit_account, debit_account
		cost_centers = doc.get_payroll_cost_centers_for_employee(row.employee, row.salary_structure)
		for cost_center, percentage in cost_centers.items():
			key = (debit_account, credit_account, cost_center)
			accruals[key] = accruals.get(key, 0) + row.amount * percentage / 100
	return accruals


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

	exclude_counterparts_from_hrms_entries(slips)
	doc.make_journal_entry = partial(make_journal_entry_with_accruals, doc, doc.make_journal_entry, slips)
	doc.make_accrual_jv_entry(slips)

	journal_entry = frappe.db.get_value("Salary Slip", slips[0].name, "journal_entry")
	if not journal_entry:
		frappe.throw(_("The Salary Slips have no amounts to post in a Journal Entry"))
	return journal_entry
