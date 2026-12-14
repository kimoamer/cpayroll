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
			("Salary Deductions", "Current Liabilities - _TC"),
			("Salary", "Indirect Expenses - _TC"),
		):
			create_account(account, "_Test Company", parent)
		payable = "_Test Payroll Payable - _TC"
		frappe.db.set_value("Company", "_Test Company", "default_payroll_payable_account", payable)
		company = frappe.get_doc("Company", "_Test Company")
		for component in frappe.get_all("Salary Component", pluck="name"):
			set_salary_component_account(component, company_list=[company.name])
		setup_salary_structure(make_employee("cpayroll@example.com", company=company.name), company)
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
		self.assertAlmostEqual(journal_entry.total_debit, gross, places=2)
		self.assertEqual(self.button_counts(entry), (0, 0))
		self.assertRaises(frappe.ValidationError, create_journal_entry, entry.name)

		# cancelling the Journal Entry brings the button back
		journal_entry.cancel()
		self.assertEqual(self.button_counts(entry), (0, slips))

	def button_counts(self, entry):
		entry.set("__onload", frappe._dict())
		onload(entry)
		return entry.get("__onload").draft_slips, entry.get("__onload").slips_without_je
