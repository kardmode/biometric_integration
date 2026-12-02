// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.ui.form.on('Employee Passkey', {
    refresh(frm) {
        if (!frm.doc.flagged) return;
        frm.dashboard.set_headline_alert(
            '<b>' + __('Flagged') + '</b> ' + __("This device's counter went backwards, which can mean its passkey was copied to another device. Disable it and enrol the device again, or clear the flag once you are sure."),
            'red'
        );
        if (frm.doc.enabled) {
            frm.add_custom_button(__('Disable This Device'), () => {
                frm.set_value('enabled', 0);
                frm.save();
            });
        }
        frm.add_custom_button(__('Clear Flag'), () => {
            frappe.confirm(__('Clear the flag? Do this only after checking the device with its owner.'), () => {
                frappe.call({
                    method: 'biometric_integration.biometric_integration.mobile.api.clear_passkey_flag',
                    args: { name: frm.doc.name },
                    freeze: true,
                    callback() { frm.reload_doc(); }
                });
            });
        });
    }
});
