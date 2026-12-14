import frappe
from erpnext.setup.doctype.employee.test_employee import make_employee
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import nowdate
from hrms.payroll.doctype.payroll_entry.payroll_entry import get_start_end_dates
from hrms.payroll.doctype.payroll_entry.test_payroll_entry import (
	create_account,
	get_payroll_entry,
	set_salary_component_account,
	setup_salary_structure,
)
from hrms.payroll.doctype.salary_component.test_salary_component import create_salary_component

from cpayroll.payroll_entry import create_journal_entry, onload, submit_salary_slips

test_dependencies = ["Company", "Holiday List"]


class TestPayrollEntry(FrappeTestCase):
	@change_settings("Payroll Settings", {"email_salary_slip_to_employee": 0})
	def test_submit_and_journal_entry_are_separate(self):
		frappe.db.set_value("Company", "_Test Company", "default_holiday_list", "_Test Holiday List")
		frappe.defaults.set_user_default("company", "_Test Company")
		# created up front: the HRMS helper returns None for an account it has just created
		for account, parent in (
			("_Test Payroll Payable", "Current Liabilities - _TC"),
			("_Test Gratuity Provision", "Current Liabilities - _TC"),
			("_Test Gratuity Expense", "Indirect Expenses - _TC"),
			("_Test Insurance Payable", "Current Liabilities - _TC"),
			("_Test Insurance Expense", "Indirect Expenses - _TC"),
			("Salary Deductions", "Current Liabilities - _TC"),
			("Salary", "Indirect Expenses - _TC"),
		):
			create_account(account, "_Test Company", parent)
		payable = "_Test Payroll Payable - _TC"
		frappe.db.set_value("Company", "_Test Company", "default_payroll_payable_account", payable)
		company = frappe.get_doc("Company", "_Test Company")
		for component in frappe.get_all("Salary Component", pluck="name"):
			set_salary_component_account(component, company_list=[company.name])
		structure = setup_salary_structure(
			make_employee("cpayroll@example.com", company=company.name), company
		)
		flags = {"do_not_include_in_total": 1}
		gratuity = create_salary_component("_Test Gratuity", **flags)
		provision = create_salary_component("_Test Gratuity Provision", type="Deduction", **flags)
		share_deduction = create_salary_component("_Test Company Share", type="Deduction", **flags)
		share_earning = create_salary_component("_Test Company Share Accrual", **flags)
		for component, account in (
			(share_deduction, "_Test Insurance Payable - _TC"),
			(share_earning, "_Test Insurance Expense - _TC"),
			(gratuity, "_Test Gratuity Expense - _TC"),
			(provision, "_Test Gratuity Provision - _TC"),
		):
			component.accounts = []
			component.append("accounts", {"company": company.name, "account": account})
			component.save()
		structure.append(
			"earnings", {"salary_component": gratuity.name, "abbr": "_TGR", "amount": 500, **flags}
		).db_insert()
		structure.append(
			"deductions", {"salary_component": share_deduction.name, "abbr": "_TCS", "amount": 300, **flags}
		).db_insert()
		frappe.clear_document_cache(structure.doctype, structure.name)
		dates = get_start_end_dates("Monthly", nowdate())
		entry = get_payroll_entry(
			start_date=dates.start_date,
			end_date=dates.end_date,
			payable_account=payable,
			currency=company.default_currency,
			company=company.name,
			cost_center="Main - _TC",
		)
		entry.submit()
		slips = len(entry.employees)
		self.assertEqual(self.button_counts(entry), (slips, 0))
		self.assertRaises(frappe.ValidationError, create_journal_entry, entry.name)

		submit_salary_slips(entry.name)
		entry.reload()
		self.assertEqual((entry.status, entry.salary_slips_submitted), ("Submitted", 1))
		self.assertEqual(self.button_counts(entry), (0, slips))
		self.assertFalse(frappe.db.exists("Journal Entry Account", {"reference_name": entry.name}))

		journal_entry = frappe.get_doc("Journal Entry", create_journal_entry(entry.name))
		gross = sum(frappe.get_all("Salary Slip", {"payroll_entry": entry.name}, pluck="base_gross_pay"))
		self.assertEqual(journal_entry.docstatus, 1)
		# not set in Payroll Settings yet, so HRMS posts the gratuity earning on its own
		self.assertAlmostEqual(journal_entry.total_debit, gross + 500 * slips, places=2)
		self.assertEqual(self.button_counts(entry), (0, 0))
		self.assertRaises(frappe.ValidationError, create_journal_entry, entry.name)

		# cancelling the Journal Entry brings the button back
		journal_entry.cancel()
		self.assertEqual(self.button_counts(entry), (0, slips))

		# an accrual component adds its own debit and credit, and is not paid to the employee
		settings = frappe.get_doc("Payroll Settings")
		settings.append(
			"accrual_components",
			{"accrual_component": provision.name, "counterpart_component": gratuity.name},
		)
		settings.append(
			"accrual_components",
			{"accrual_component": share_earning.name, "counterpart_component": share_deduction.name},
		)
		settings.save()
		accrual, share = 500 * slips, 300 * slips
		journal_entry = frappe.get_doc("Journal Entry", create_journal_entry(entry.name))
		self.assertAlmostEqual(journal_entry.total_debit, gross + accrual + share, places=2)
		rows = {d.account: (d.debit, d.credit) for d in journal_entry.accounts}
		self.assertEqual(rows["_Test Gratuity Expense - _TC"], (accrual, 0))
		self.assertEqual(rows["_Test Gratuity Provision - _TC"], (0, accrual))
		self.assertEqual(rows["_Test Insurance Expense - _TC"], (share, 0))
		self.assertEqual(rows["_Test Insurance Payable - _TC"], (0, share))
		net_pay = sum(frappe.get_all("Salary Slip", {"payroll_entry": entry.name}, pluck="net_pay"))
		self.assertAlmostEqual(rows[payable][1], net_pay, places=2)
		self.assertAlmostEqual(entry.make_bank_entry().total_debit, net_pay, places=2)

	def button_counts(self, entry):
		entry.set("__onload", frappe._dict())
		onload(entry)
		return entry.get("__onload").draft_slips, entry.get("__onload").slips_without_je
