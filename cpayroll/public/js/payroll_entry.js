frappe.ui.form.on("Payroll Entry", {
	// replaces the HRMS handler: frm.events keeps only the last one registered
	add_context_buttons: function (frm) {
		if (frm.doc.status === "Queued") return;

		if (!frm.doc.salary_slips_created) {
			if (frm.doc.status === "Failed") {
				frm.add_custom_button(__("Create Salary Slips"), () =>
					frm.trigger("create_salary_slip")
				).addClass("btn-primary");
			}
			return;
		}

		const { draft_slips, slips_without_je, submitted_ss } = frm.doc.__onload || {};

		if (draft_slips) {
			frm.add_custom_button(__("Submit Salary Slip"), () =>
				frappe.confirm(
					__(
						"This will submit {0} Salary Slips without creating a Journal Entry. Proceed?",
						[draft_slips]
					),
					() =>
						cpayroll_call(frm, "submit_salary_slips", __("Submitting Salary Slips..."))
				)
			).addClass("btn-primary");
		}

		if (slips_without_je) {
			let message = __(
				"This will create the accrual Journal Entry for {0} Salary Slips. Proceed?",
				[slips_without_je]
			);
			if (draft_slips) {
				message +=
					"<br><br>" +
					__("{0} Salary Slips are still draft and will not be included.", [
						draft_slips,
					]);
			}
			frm.add_custom_button(__("Create Journal Entry"), () =>
				frappe.confirm(message, () =>
					cpayroll_call(frm, "create_journal_entry", __("Creating Journal Entry..."))
				)
			).addClass("btn-primary");
		} else if (frm.doc.salary_slips_submitted || submitted_ss) {
			frm.events.add_bank_entry_button(frm);
		}
	},
});

// every app's form script shares one scope, so the name is prefixed
const cpayroll_call = (frm, method, freeze_message) =>
	frappe.call({
		method: `cpayroll.payroll_entry.${method}`,
		args: { payroll_entry: frm.doc.name },
		freeze: true,
		freeze_message,
		callback: () => frm.reload_doc(),
	});
