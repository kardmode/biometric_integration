// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.listview_settings['Mobile Punch'] = {
    add_fields: ['status', 'flags_text'],
    get_indicator(doc) {
        const colors = { 'Accepted': 'green', 'Pending Review': 'orange', 'Rejected': 'red' };
        return [__(doc.status), colors[doc.status] || 'gray', 'status,=,' + doc.status];
    },
    onload(listview) {
        const isHR = (frappe.user_roles || []).some(r => ['HR Manager', 'System Manager'].includes(r));
        if (!isHR) return;
        const run = (action) => {
            const names = listview.get_checked_items(true);
            if (!names.length) { frappe.msgprint(__('Select the punches first.')); return; }
            mobile_punch_review(names, action, () => listview.refresh());
        };
        listview.page.add_actions_menu_item(__('Approve Selected'), () => run('approve'), false);
        listview.page.add_actions_menu_item(__('Reject Selected'), () => run('reject'), false);
        listview.page.add_inner_button(__('Pending Review'), () => listview.filter_area.add([[ 'Mobile Punch', 'status', '=', 'Pending Review' ]]));
    }
};
