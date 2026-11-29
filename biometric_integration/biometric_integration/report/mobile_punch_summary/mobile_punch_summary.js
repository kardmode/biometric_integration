// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.query_reports['Mobile Punch Summary'] = {
    filters: [
        { fieldname: 'from_date', label: __('From'), fieldtype: 'Date', default: frappe.datetime.add_days(frappe.datetime.get_today(), -30), reqd: 1 },
        { fieldname: 'to_date', label: __('To'), fieldtype: 'Date', default: frappe.datetime.get_today(), reqd: 1 },
        { fieldname: 'employee', label: __('Employee'), fieldtype: 'Link', options: 'Employee' },
        { fieldname: 'site', label: __('Site'), fieldtype: 'Link', options: 'Attendance Site' },
        { fieldname: 'group_by', label: __('One Row Per'), fieldtype: 'Select', options: 'Employee\nEmployee and Day', default: 'Employee' },
    ],
};
