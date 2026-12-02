// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.listview_settings['Biometric Activity Log'] = {
    add_fields: ['kind', 'severity', 'resolved', 'area'],
    hide_name_column: true,
    get_indicator(doc) {
        if (doc.kind === 'Problem' && doc.resolved) return [__('Resolved'), 'green', 'resolved,=,1'];
        const colors = { 'Error': 'red', 'Warning': 'orange', 'Info': 'blue' };
        return [__(doc.kind), colors[doc.severity] || 'gray', 'kind,=,' + doc.kind];
    },
    onload(listview) {
        const isHR = (frappe.user_roles || []).some(r => ['HR Manager', 'System Manager'].includes(r));
        if (!isHR) return;
        listview.page.add_actions_menu_item(__('Mark Resolved'), () => {
            const names = listview.get_checked_items(true);
            if (!names.length) { frappe.msgprint(__('Select the problems first.')); return; }
            frappe.call({
                method: 'biometric_integration.biometric_integration.activity.mark_resolved',
                args: { names: names },
                freeze: true,
                callback(r) {
                    if (!r.message) return;
                    frappe.show_alert({ message: __('{0} marked resolved', [r.message.resolved]), indicator: 'green' });
                    listview.refresh();
                }
            });
        }, false);
        listview.page.add_inner_button(__('Open Problems'), () => {
            listview.filter_area.clear().then(() => listview.filter_area.add([
                ['Biometric Activity Log', 'kind', '=', 'Problem'],
                ['Biometric Activity Log', 'resolved', '=', 0],
            ]));
        });
    }
};
