/** @odoo-module **/

import { registry } from "@web/core/registry";
import { Component } from "@odoo/owl";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { useService } from "@web/core/utils/hooks";

export class PurchaseRequestLinksField extends Component {
    static template = "purchase_custom.PurchaseRequestLinksField";
    static props = {
        ...standardFieldProps,
    };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
    }

    get requests() {
        const list = this.props.record.data[this.props.name];
        return (list?.records || [])
            .filter((record) => record.resId)
            .map((record) => ({
                id: record.resId,
                name: record.data.display_name || record.resId,
                href: `/odoo/approval.request/${record.resId}`,
            }));
    }

    async openRequest(resId) {
        const action = await this.orm.call(
            "approval.request",
            "get_formview_action",
            [[resId]],
            { context: this.props.record.context }
        );
        await this.action.doAction(action);
    }
}

export const purchaseRequestLinksField = {
    component: PurchaseRequestLinksField,
    displayName: "Purchase Request Links",
    supportedTypes: ["many2many"],
    relatedFields: () => [{ name: "display_name", type: "char" }],
};

registry.category("fields").add("purchase_request_links", purchaseRequestLinksField);
