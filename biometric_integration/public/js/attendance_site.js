// Copyright (c) 2026, NDV and contributors
// For license information, please see license.txt

frappe.ui.form.on('Attendance Site', {
    refresh(frm) {
        const w = frm.fields_dict.map_link && frm.fields_dict.map_link.$wrapper;
        if (!w) return;
        if (frm.doc.latitude && frm.doc.longitude) {
            const url = 'https://www.openstreetmap.org/?mlat=' + frm.doc.latitude + '&mlon=' + frm.doc.longitude + '#map=18/' + frm.doc.latitude + '/' + frm.doc.longitude;
            w.html('<a target="_blank" rel="noopener noreferrer" href="' + url + '">' + __('Open on map') + '</a> &nbsp; <span class="text-muted">' + __('Tip: in a map app, press and hold the spot, then copy the latitude and longitude.') + '</span>');
        } else {
            w.html('');
        }
    }
});

frappe.ui.form.on('Attendance Site', {
    refresh(frm) {
        frm.add_custom_button(__('Use My Current Location'), () => {
            if (!navigator.geolocation) { frappe.msgprint(__('This browser cannot read a location.')); return; }
            navigator.geolocation.getCurrentPosition(pos => {
                frm.set_value('latitude', pos.coords.latitude);
                frm.set_value('longitude', pos.coords.longitude);
                frappe.show_alert({ message: __('Position set (accurate to about {0} m). Do this while standing at the site.', [Math.round(pos.coords.accuracy)]), indicator: 'green' });
            }, () => frappe.msgprint(__('Could not read your location. Allow location for this site and try again.')), { enableHighAccuracy: true, timeout: 20000 });
        });
    }
});
