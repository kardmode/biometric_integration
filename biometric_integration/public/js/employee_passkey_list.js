// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.listview_settings['Employee Passkey'] = {
    add_fields: ['flagged', 'enabled'],
    get_indicator(doc) {
        if (doc.flagged && doc.enabled) return [__('Flagged'), 'red', 'flagged,=,1'];
        if (!doc.enabled) return [__('Disabled'), 'gray', 'enabled,=,0'];
        return [__('Active'), 'green', 'enabled,=,1'];
    },
    onload(listview) {
        listview.page.add_inner_button(__('Flagged'), () => {
            listview.filter_area.clear().then(() => listview.filter_area.add([['Employee Passkey', 'flagged', '=', 1]]));
        });
    }
};
