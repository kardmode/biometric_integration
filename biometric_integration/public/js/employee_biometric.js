// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.ui.form.on('Employee', {
    refresh(frm) {
        // Enforce permission: only System Manager, HR Manager, or Administrator can edit physical access roles / admin flags
        const isManager = (frappe.user_roles || []).includes('System Manager') || (frappe.user_roles || []).includes('HR Manager') || frappe.session.user === 'Administrator';
        frm.set_df_property('custom_biometric_access_roles', 'read_only', !isManager);
        frm.set_df_property('custom_biometric_blacklisted', 'read_only', !isManager);
        frm.set_df_property('custom_biometric_device_admin', 'read_only', !isManager);

        if (frm.is_new()) return;

        // Custom buttons for Biometric Credential Management
        frm.add_custom_button(__('Sync to Terminals'), function() {
            frappe.call({
                method: 'biometric_integration.biometric_integration.employee_sync.sync_employee_to_devices',
                args: { employee_name: frm.doc.name },
                freeze: true,
                freeze_message: __('Syncing credentials to Biometric Devices...'),
                callback: function(r) {
                    if (r.message) {
                        const res = r.message;
                        const indicator = res.status === 'success' ? 'green' : (res.status === 'warning' ? 'orange' : 'red');
                        frappe.msgprint({
                            title: __('Biometric Sync Result'),
                            indicator: indicator,
                            message: res.message
                        });
                        frm.reload_doc();
                    }
                }
            });
        }, __('Biometric Access'));

        frm.add_custom_button(__('Revoke Access'), function() {
            frappe.confirm(
                __('Are you sure you want to revoke biometric and door access for <b>{0}</b> across all physical terminals?', [frm.doc.employee_name || frm.doc.name]),
                function() {
                    frappe.call({
                        method: 'biometric_integration.biometric_integration.employee_sync.remove_employee_from_devices',
                        args: { employee_name: frm.doc.name },
                        freeze: true,
                        freeze_message: __('Revoking access on all terminals...'),
                        callback: function(r) {
                            if (r.message) {
                                frappe.msgprint({
                                    title: __('Access Revoked'),
                                    indicator: 'orange',
                                    message: r.message.message
                                });
                                frm.reload_doc();
                            }
                        }
                    });
                }
            );
        }, __('Biometric Access'));

        frm.add_custom_button(__('Fetch Face from Terminal'), function() {
            frappe.call({
                method: 'biometric_integration.biometric_integration.employee_sync.fetch_face_from_device',
                args: { employee_name: frm.doc.name },
                freeze: true,
                freeze_message: __('Downloading biometric face capture from terminal...'),
                callback: function(r) {
                    if (r.message) {
                        const res = r.message;
                        const indicator = res.status === 'success' ? 'green' : 'red';
                        frappe.msgprint({
                            title: res.status === 'success' ? __('Face Capture Saved') : __('Face Retrieval Failed'),
                            indicator: indicator,
                            message: res.message
                        });
                        if (res.status === 'success') {
                            frm.reload_doc();
                        }
                    }
                }
            });
        }, __('Biometric Access'));

        // Display sync status indicator on form if available
        if (frm.doc.custom_biometric_sync_status) {
            let color = 'gray';
            if (frm.doc.custom_biometric_sync_status === 'Synced') color = 'green';
            else if (frm.doc.custom_biometric_sync_status === 'Pending') color = 'orange';
            else if (frm.doc.custom_biometric_sync_status === 'Failed') color = 'red';

            const faceStatus = frm.doc.custom_biometric_face_image ? __(' | Face: Enrolled') : __(' | Face: None');
            const enrolledId = frm.doc.custom_biometric_device_enrolled_id ? __(' | Hardware ID: {0}', [frm.doc.custom_biometric_device_enrolled_id]) : '';
            
            frm.dashboard.set_headline_alert(
                __('Biometric Sync: <b>{0}</b> (Last Synced: {1}){2}{3}', [
                    frm.doc.custom_biometric_sync_status,
                    frm.doc.custom_biometric_last_synced || __('Never'),
                    enrolledId,
                    faceStatus
                ]),
                color
            );

            // If ID changed and not yet synced to hardware, alert HR
            const currentId = (frm.doc.attendance_device_id || frm.doc.name || '').trim();
            const enrolled = (frm.doc.custom_biometric_device_enrolled_id || '').trim();
            if (enrolled && currentId && enrolled !== currentId) {
                frm.dashboard.add_comment(
                    __('Device ID has changed! Terminal currently has <b>{0}</b>, but Attendance ID is set to <b>{1}</b>. Click <b>Biometric Access &gt; Sync to Terminals</b> to migrate the hardware ID and credentials.', [enrolled, currentId]),
                    'orange',
                    true
                );
            }
        }
    },

    attendance_device_id(frm) {
        if (frm.doc.attendance_device_id) {
            const raw = frm.doc.attendance_device_id;
            const cleaned = raw.replace(/[^a-zA-Z0-9]/g, '');
            if (raw !== cleaned) {
                frm.set_value('attendance_device_id', cleaned);
                frappe.show_alert({
                    message: __('Hardware Terminal ID sanitized: special characters removed ({0} &rarr; {1})', [raw, cleaned]),
                    indicator: 'blue'
                });
            }
        }
    }
});


// Phone punching (Mobile Punch): HR issues a one-time enrolment link
frappe.ui.form.on('Employee', {
    refresh(frm) {
        if (frm.is_new()) return;
        const isHR = (frappe.user_roles || []).some(r => ['HR Manager', 'System Manager'].includes(r));
        if (!isHR || frm.doc.status !== 'Active') return;
        frm.add_custom_button(__('Issue Phone Enrolment Link'), function() {
            frappe.call({
                method: 'biometric_integration.biometric_integration.mobile.api.issue_enrolment_link',
                args: { employee: frm.doc.name },
                freeze: true,
                callback(r) {
                    if (!r.message) return;
                    frappe.msgprint({
                        title: __('Phone Enrolment Link'),
                        indicator: 'green',
                        message: __('Send this link to {0}. It works once, on their phone, and expires {1}. It cannot be shown again.', [frm.doc.employee_name, frappe.datetime.str_to_user(r.message.expires_on)])
                            + '<br><br><input class="form-control" readonly value="' + frappe.utils.escape_html(r.message.url) + '" onclick="this.select()">'
                    });
                }
            });
        }, __('Biometric Access'));
        frm.add_custom_button(__('Phone Passkeys'), function() {
            frappe.set_route('List', 'Employee Passkey', { employee: frm.doc.name });
        }, __('Biometric Access'));
        frm.add_custom_button(__('Revoke All Phones'), function() {
            frappe.confirm(__('Disable every phone passkey of {0}? They will need a new enrolment link to punch again. Use this for a lost or stolen phone.', [frm.doc.employee_name]), function() {
                frappe.call({
                    method: 'biometric_integration.biometric_integration.mobile.api.revoke_all_phones',
                    args: { employee: frm.doc.name },
                    freeze: true,
                    callback: function(r) {
                        if (r.message) frappe.show_alert({ message: __('{0} phone(s) revoked.', [r.message.revoked]), indicator: 'green' });
                        frm.reload_doc();
                    }
                });
            });
        }, __('Biometric Access'));
        frm.add_custom_button(__('Phone Door Unlocks'), function() {
            frappe.set_route('List', 'Door Access Log', { employee: frm.doc.name, access_method: 'Mobile Passkey' });
        }, __('Biometric Access'));
    }
});

// A flagged device passkey is shown on the Employee as well, so it is seen without opening the passkey list.
frappe.ui.form.on('Employee', {
    refresh(frm) {
        const isHR = (frappe.user_roles || []).some(r => ['HR Manager', 'System Manager'].includes(r));
        if (frm.is_new() || !isHR) return;
        frappe.db.count('Employee Passkey', { filters: { employee: frm.doc.name, flagged: 1, enabled: 1 } }).then(count => {
            if (!count) return;
            frm.dashboard.set_headline_alert(
                '<b>' + __('Device flagged') + '</b> ' + __('{0} device passkey(s) of this employee may have been copied.', [count]) +
                ' <a href="#" class="flagged-passkeys">' + __('Review') + '</a>',
                'red'
            );
            frm.dashboard.wrapper.find('.flagged-passkeys').on('click', e => {
                e.preventDefault();
                frappe.set_route('List', 'Employee Passkey', { employee: frm.doc.name, flagged: 1 });
            });
        });
    }
});
