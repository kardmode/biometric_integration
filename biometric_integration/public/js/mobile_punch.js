// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

const mobile_punch_review = (names, action, done) => {
    const send = (note) => frappe.call({
        method: 'biometric_integration.biometric_integration.mobile.api.review_punches',
        args: { names: names, action: action, note: note || '' },
        freeze: true,
        callback(r) {
            if (!r.message) return;
            const m = r.message;
            frappe.show_alert({ message: __('Approved {0}, rejected {1}, skipped {2}', [m.approved, m.rejected, m.skipped]), indicator: 'green' });
            done && done();
        }
    });
    frappe.prompt([{ fieldname: 'note', fieldtype: 'Small Text', label: __('Note (optional)') }],
        (v) => send(v.note), action === 'approve' ? __('Approve punches') : __('Reject punches'));
};

frappe.ui.form.on('Mobile Punch', {
    refresh(frm) {
        if (frm.doc.latitude && frm.doc.longitude) {
            const url = 'https://www.openstreetmap.org/?mlat=' + frm.doc.latitude + '&mlon=' + frm.doc.longitude + '#map=18/' + frm.doc.latitude + '/' + frm.doc.longitude;
            frm.fields_dict.map_link.$wrapper.html('<a target="_blank" rel="noopener noreferrer" href="' + url + '">' + __('Open on map') + '</a>');
        } else {
            frm.fields_dict.map_link.$wrapper.html('');
        }
        if (frm.doc.status === 'Pending Review') {
            frm.add_custom_button(__('Approve'), () => mobile_punch_review([frm.doc.name], 'approve', () => frm.reload_doc()));
            frm.add_custom_button(__('Reject'), () => mobile_punch_review([frm.doc.name], 'reject', () => frm.reload_doc()));
        }
    }
});
