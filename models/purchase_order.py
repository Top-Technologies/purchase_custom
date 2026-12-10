from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    user_id = fields.Many2one(string='Purchaser')
    vendor_status = fields.Selection(
        related='partner_id.vendor_status',
        string='Vendor Status',
        store=True,
        readonly=True,
    )
    partner_license_status_id = fields.Many2one(
        related='partner_id.license_status_id',
        string='License Status',
        store=True,
        readonly=True,
    )
    partner_license_status_color = fields.Selection(
        related='partner_id.license_status_color',
        string='License Status Color',
    )
    purchase_request_ids = fields.Many2many(
        'approval.request',
        'purchase_order_purchase_request_rel',
        'purchase_order_id',
        'approval_request_id',
        string='PR Reference',
        copy=False,
    )
    purchase_request_ref = fields.Char(
        string='PR Reference',
        copy=False,
        tracking=True,
        help='One or more purchase request references, separated by commas.',
    )
    vendor_compliance_alert = fields.Text(compute='_compute_vendor_compliance_alert')
    vendor_compliance_alert_level = fields.Selection(
        selection=[
            ('warning', 'Warning'),
            ('danger', 'Danger'),
        ],
        compute='_compute_vendor_compliance_alert',
    )

    @api.depends(
        'partner_id',
        'partner_id.vendor_status',
        'partner_id.license_number',
        'partner_id.license_expiry_date',
    )
    def _compute_vendor_compliance_alert(self):
        today = fields.Date.context_today(self)
        threshold = self.env['res.partner']._get_license_warning_days()
        for order in self:
            message, level = order._compliance_alert_values(today, threshold)
            order.vendor_compliance_alert = message
            order.vendor_compliance_alert_level = level

    @api.onchange('partner_id')
    def _onchange_partner_id_vendor_compliance(self):
        if not self.partner_id:
            return
        today = fields.Date.context_today(self)
        threshold = self.env['res.partner']._get_license_warning_days()
        message, _level = self._compliance_alert_values(today, threshold)
        if message:
            return {
                'warning': {
                    'title': _('Vendor Compliance'),
                    'message': message,
                },
            }

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        partners = self.env['res.partner']
        for vals in vals_list:
            vals = dict(vals)
            if vals.get('purchase_request_ref'):
                vals['purchase_request_ref'] = self._normalize_purchase_request_ref(vals['purchase_request_ref'])
                vals['origin'] = self._merge_origin(vals.get('origin'), vals['purchase_request_ref'])
            if vals.get('partner_id'):
                partners |= self.env['res.partner'].browse(vals['partner_id'])
            prepared.append(vals)
        self._check_partners_not_blocked(partners)
        orders = super().create(prepared)
        orders.filtered('purchase_request_ref')._link_purchase_request_refs()
        return orders

    def write(self, vals):
        if self.env.context.get('skip_vendor_pr_origin_sync'):
            return super().write(vals)
        vals = dict(vals)
        if 'purchase_request_ref' in vals:
            vals['purchase_request_ref'] = self._normalize_purchase_request_ref(vals.get('purchase_request_ref'))
        if vals.get('partner_id'):
            self._check_partners_not_blocked(self.env['res.partner'].browse(vals['partner_id']))
        result = super().write(vals)
        if vals.get('purchase_request_ref'):
            self._link_purchase_request_refs()
            for order in self:
                origin = order._merge_origin(order.origin, order.purchase_request_ref)
                if origin != (order.origin or ''):
                    order.with_context(skip_vendor_pr_origin_sync=True).write({'origin': origin})
        elif 'purchase_request_ids' in vals:
            for order in self:
                ref = ', '.join(order.purchase_request_ids.mapped('name'))
                updates = {}
                if ref != (order.purchase_request_ref or ''):
                    updates['purchase_request_ref'] = ref
                origin = order._merge_origin(order.origin, ref)
                if origin != (order.origin or ''):
                    updates['origin'] = origin
                if updates:
                    order.with_context(skip_vendor_pr_origin_sync=True).write(updates)
        return result

    def button_confirm(self):
        self._check_partners_not_blocked(self.partner_id)
        self._check_under_review_on_confirm()
        self._check_expired_license_on_confirm()
        return super().button_confirm()

    def _link_purchase_request_refs(self):
        if 'approval.request' not in self.env:
            return
        for order in self.filtered('purchase_request_ref'):
            requests = order._approval_requests_from_ref(order.purchase_request_ref)
            missing = requests - order.purchase_request_ids
            if missing:
                order.with_context(skip_vendor_pr_origin_sync=True).write({
                    'purchase_request_ids': [Command.link(request.id) for request in missing],
                })

    @api.model
    def _approval_requests_from_ref(self, raw):
        parts = []
        for chunk in (raw or '').replace(';', ',').split(','):
            ref = ' '.join(chunk.split())
            if ref and ref not in parts:
                parts.append(ref)
        if not parts or 'approval.request' not in self.env:
            return self.env['approval.request']
        return self.env['approval.request'].sudo().search([('name', 'in', parts)])

    @api.model
    def _link_existing_purchase_request_refs(self):
        orders = self.search([
            ('purchase_request_ref', '!=', False),
            ('purchase_request_ids', '=', False),
        ])
        orders._link_purchase_request_refs()

    def _append_purchase_request_ref(self, reference):
        reference = (reference or '').strip()
        if not reference:
            return
        for order in self:
            merged = self._normalize_purchase_request_ref(
                ', '.join(part for part in (order.purchase_request_ref, reference) if part)
            )
            if merged and merged != (order.purchase_request_ref or ''):
                order.write({'purchase_request_ref': merged})

    def _compliance_alert_values(self, today, threshold):
        self.ensure_one()
        partner = self.partner_id
        if not partner:
            return False, False
        messages = []
        level = False
        if partner.vendor_status == 'blocked':
            level = 'danger'
            messages.append(_(
                '%(vendor)s is blocked. This RFQ cannot be saved or confirmed.',
                vendor=partner.display_name,
            ))
        elif partner.vendor_status == 'under_review':
            level = 'warning'
            messages.append(_(
                '%(vendor)s is under review. A Vendor Compliance Manager or a Purchase Administrator must confirm the order.',
                vendor=partner.display_name,
            ))
        license_status = partner._license_status_for_date(partner.license_expiry_date, today, threshold)
        if partner.vendor_status == 'expired':
            level = 'danger'
            messages.append(_(
                '%(vendor)s is expired. This RFQ cannot be saved or confirmed.',
                vendor=partner.display_name,
            ))
        if license_status == 'expired':
            level = 'danger'
            messages.append(_(
                'The license of %(vendor)s expired on %(date)s.',
                vendor=partner.display_name,
                date=fields.Date.to_string(partner.license_expiry_date),
            ))
        elif license_status == 'expiring_soon':
            level = level or 'warning'
            messages.append(_(
                'The license of %(vendor)s expires on %(date)s.',
                vendor=partner.display_name,
                date=fields.Date.to_string(partner.license_expiry_date),
            ))
        return ('\n'.join(messages) or False), level

    @api.model
    def _check_partners_not_blocked(self, partners):
        blocked = partners.filtered(lambda partner: partner.vendor_status == 'blocked')
        if blocked:
            raise ValidationError(_(
                'You cannot create or confirm a purchase order for a blocked vendor: %(vendors)s.',
                vendors=', '.join(blocked.mapped('display_name')),
            ))
        expired = partners.filtered(lambda partner: partner.vendor_status == 'expired')
        if expired:
            raise ValidationError(_(
                'You cannot create or confirm a purchase order for an expired vendor: %(vendors)s.',
                vendors=', '.join(expired.mapped('display_name')),
            ))

    def _check_under_review_on_confirm(self):
        if self.env['res.partner']._is_vendor_compliance_manager():
            return
        under_review = self.filtered(lambda order: order.partner_id.vendor_status == 'under_review')
        if under_review:
            raise ValidationError(_(
                'Only a Vendor Compliance Manager or a Purchase Administrator can confirm an order for a vendor under review: %(vendors)s.',
                vendors=', '.join(under_review.partner_id.mapped('display_name')),
            ))

    def _check_expired_license_on_confirm(self):
        if not self._block_expired_vendor_po():
            return
        today = fields.Date.context_today(self)
        threshold = self.env['res.partner']._get_license_warning_days()
        expired = self.filtered(
            lambda order: order.partner_id._license_status_for_date(
                order.partner_id.license_expiry_date, today, threshold,
            ) == 'expired'
        )
        if expired:
            raise ValidationError(_(
                'Confirmation is blocked because the vendor license is expired: %(vendors)s.',
                vendors=', '.join(expired.partner_id.mapped('display_name')),
            ))

    @api.model
    def _block_expired_vendor_po(self):
        value = self.env['ir.config_parameter'].sudo().get_param(
            'purchase_custom.block_expired_vendor_po',
            'False',
        )
        return str(value).strip().lower() in ('1', 'true', 'yes')

    @api.model
    def _normalize_purchase_request_ref(self, raw):
        parts = []
        for chunk in (raw or '').replace(';', ',').split(','):
            ref = ' '.join(chunk.split())
            if ref and ref not in parts:
                parts.append(ref)
        if not parts or 'approval.request' not in self.env:
            return ', '.join(parts)
        requests = self.env['approval.request'].sudo().search([('name', 'in', parts)])
        known = {request.name: request.name for request in requests}
        return ', '.join(known.get(ref, ref) for ref in parts)

    @api.model
    def _merge_origin(self, origin, purchase_request_ref):
        parts = []
        for source in (origin, purchase_request_ref):
            for chunk in (source or '').split(','):
                item = chunk.strip()
                if item and item not in parts:
                    parts.append(item)
        return ', '.join(parts)
