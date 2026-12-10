from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class ResPartner(models.Model):
    _inherit = 'res.partner'

    TRADE_TYPE_SELECTION = [
        ('manufacturing', 'Manufacturing'),
        ('wholesale', 'Wholesale'),
        ('retail', 'Retail'),
        ('service', 'Service Provider'),
    ]
    VENDOR_STATUS_SELECTION = [
        ('inactive', 'Inactive'),
        ('active', 'Active'),
        ('under_review', 'Under Review'),
        ('expired', 'Expired'),
        ('blocked', 'Blocked'),
    ]

    trade_type = fields.Selection(
        selection=TRADE_TYPE_SELECTION,
        string='Trade Type',
        tracking=True,
    )
    trade_name = fields.Char(string='Trade Name', tracking=True)
    license_number = fields.Char(
        string='License Number',
        tracking=True,
        copy=False,
        index=True,
    )
    license_expiry_date = fields.Date(
        string='License Expiry Date',
        tracking=True,
        index=True,
    )
    registration_number = fields.Char(string='Registration Number', tracking=True)
    registration_date = fields.Date(string='Registration Date', tracking=True)
    license_status_id = fields.Many2one(
        'purchase.license.status',
        string='License Status',
        default=lambda self: self._default_license_status_id(),
        tracking=True,
        index=True,
        ondelete='restrict',
    )
    license_status_color = fields.Selection(
        related='license_status_id.color',
        string='License Status Color',
    )
    vendor_status = fields.Selection(
        selection=VENDOR_STATUS_SELECTION,
        string='Vendor Status',
        default='inactive',
        required=True,
        tracking=True,
        index=True,
    )
    can_edit_vendor_status = fields.Boolean(compute='_compute_can_edit_vendor_status')

    _license_number_company_uniq = models.UniqueIndex(
        '(license_number, COALESCE(company_id, 0)) WHERE license_number IS NOT NULL',
        'License Number must be unique per company.',
    )

    @api.onchange('license_status_id')
    def _onchange_license_status_id(self):
        if not self.license_status_id:
            return
        default_status = self._default_license_status_id()
        if (
            not self._origin
            and self.vendor_status == 'inactive'
            and default_status
            and self.license_status_id == default_status
        ):
            return
        self.vendor_status = self.license_status_id.vendor_status or 'active'

    def _compute_can_edit_vendor_status(self):
        allowed = self._is_vendor_compliance_manager()
        for partner in self:
            partner.can_edit_vendor_status = allowed

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        default_status = self._default_license_status_id()
        for vals in vals_list:
            vals = dict(vals)
            if 'license_number' in vals:
                vals['license_number'] = self._normalize_license_number(vals.get('license_number'))
            if 'vendor_status' not in vals:
                vals['vendor_status'] = 'inactive'
            if vals['vendor_status'] not in ('inactive', 'active'):
                self._check_vendor_status_access()
            if 'license_status_id' in vals:
                chosen = vals['license_status_id']
                chosen_id = chosen.id if isinstance(chosen, models.BaseModel) else chosen
                if not default_status or chosen_id != default_status.id:
                    self._check_vendor_status_access()
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        vals = dict(vals)
        if 'license_number' in vals:
            vals['license_number'] = self._normalize_license_number(vals.get('license_number'))
        if 'license_status_id' in vals and 'vendor_status' not in vals:
            vals['vendor_status'] = self._vendor_status_for_license(vals['license_status_id'])
        if (
            'vendor_status' in vals
            and not self.env.context.get('skip_license_status_access')
            and any(partner.vendor_status != vals['vendor_status'] for partner in self)
        ):
            self._check_vendor_status_access()
        if 'license_status_id' in vals and not self.env.context.get('skip_license_status_access'):
            chosen = vals['license_status_id']
            chosen_id = chosen.id if isinstance(chosen, models.BaseModel) else chosen
            if any(partner.license_status_id.id != chosen_id for partner in self):
                self._check_vendor_status_access()
        return super().write(vals)

    @api.constrains('license_number', 'company_id')
    def _check_license_number_unique(self):
        for partner in self.filtered('license_number'):
            duplicate = self.search_count([
                ('id', '!=', partner.id),
                ('license_number', '=', partner.license_number),
                ('company_id', '=', partner.company_id.id),
            ], limit=1)
            if duplicate:
                raise ValidationError(_(
                    'License Number "%(number)s" is already used on another contact of %(company)s.',
                    number=partner.license_number,
                    company=partner.company_id.display_name or _('shared contacts'),
                ))

    @api.model
    def _normalize_license_number(self, number):
        return (number or '').strip() or False

    @api.model
    def _get_license_warning_days(self):
        raw = self.env['ir.config_parameter'].sudo().get_param(
            'purchase_custom.license_warning_days',
            '30',
        )
        try:
            days = int(raw)
        except (TypeError, ValueError):
            days = 30
        return max(days, 1)

    @api.model
    def _license_status_for_date(self, expiry, today, threshold):
        if not expiry:
            return 'no_license'
        days_left = (expiry - today).days
        if days_left <= 0:
            return 'expired'
        if days_left <= threshold:
            return 'expiring_soon'
        return 'valid'

    @api.model
    def _is_vendor_compliance_manager(self):
        if self.env.su:
            return True
        user = self.env.user
        return (
            user.has_group('purchase_custom.group_vendor_compliance_manager')
            or user.has_group('purchase.group_purchase_manager')
        )

    @api.model
    def _vendor_status_for_license(self, license_status):
        if isinstance(license_status, models.BaseModel):
            status = license_status
        else:
            status = self.env['purchase.license.status'].browse(license_status).exists()
        return status.vendor_status or 'active'

    @api.model
    def _default_license_status_id(self):
        return self.env.ref('purchase_custom.license_status_active', raise_if_not_found=False)

    @api.model
    def _check_vendor_status_access(self):
        if self._is_vendor_compliance_manager():
            return
        raise AccessError(_(
            'Only a Vendor Compliance Manager or a Purchase Administrator can change License Status.'
        ))

    @api.model
    def _sync_vendor_status_on_upgrade(self):
        status_by_vendor = {
            'active': self.env.ref('purchase_custom.license_status_active', raise_if_not_found=False),
            'under_review': self.env.ref('purchase_custom.license_status_not_found', raise_if_not_found=False),
            'expired': self.env.ref('purchase_custom.license_status_expired', raise_if_not_found=False),
            'blocked': self.env.ref('purchase_custom.license_status_blocked', raise_if_not_found=False),
        }
        active = status_by_vendor['active']
        if not active:
            return
        for vendor_status, status in status_by_vendor.items():
            if not status:
                continue
            partners = self.sudo().with_context(active_test=False).search([
                ('license_status_id', '=', False),
                ('vendor_status', '=', vendor_status),
            ])
            if partners:
                partners.with_context(skip_license_status_access=True, tracking_disable=True).write({
                    'license_status_id': status.id,
                })
        remaining = self.sudo().with_context(active_test=False).search([('license_status_id', '=', False)])
        if remaining:
            remaining.with_context(skip_license_status_access=True, tracking_disable=True).write({
                'license_status_id': active.id,
            })

    @api.model
    def _cron_vendor_license_reminders(self):
        today = fields.Date.context_today(self)
        threshold = self._get_license_warning_days()
        due = self.search([
            ('supplier_rank', '>', 0),
            ('license_expiry_date', 'in', [today, today + timedelta(days=threshold)]),
        ])
        due._schedule_license_reminders(today, threshold)

    def _schedule_license_reminders(self, today, threshold):
        for partner in self:
            expiry = partner.license_expiry_date
            if expiry == today:
                summary = _('Vendor license expired')
                note = _(
                    'The license %(number)s of %(vendor)s expired on %(date)s.',
                    number=partner.license_number or _('(no number)'),
                    vendor=partner.display_name,
                    date=fields.Date.to_string(expiry),
                )
            elif expiry == today + timedelta(days=threshold):
                summary = _('Vendor license expiring soon')
                note = _(
                    'The license %(number)s of %(vendor)s expires on %(date)s (%(days)s days).',
                    number=partner.license_number or _('(no number)'),
                    vendor=partner.display_name,
                    date=fields.Date.to_string(expiry),
                    days=threshold,
                )
            else:
                continue
            created = partner._schedule_license_activity(summary, note, expiry)
            if created or not partner._license_reminder_users():
                if not partner._has_license_chatter_note(summary):
                    partner.message_post(
                        body=_('%(summary)s. %(note)s', summary=summary, note=note),
                        subtype_xmlid='mail.mt_note',
                    )

    def _schedule_license_activity(self, summary, note, deadline):
        self.ensure_one()
        created = False
        activity_model = self.env['mail.activity'].sudo()
        for user in self._license_reminder_users():
            already = activity_model.search_count([
                ('res_model', '=', 'res.partner'),
                ('res_id', '=', self.id),
                ('user_id', '=', user.id),
                ('summary', '=', summary),
                ('date_deadline', '=', deadline),
            ], limit=1)
            if already:
                continue
            self.activity_schedule(
                'mail.mail_activity_data_todo',
                date_deadline=deadline,
                summary=summary,
                note=note,
                user_id=user.id,
            )
            created = True
        return created

    def _has_license_chatter_note(self, summary):
        self.ensure_one()
        return bool(self.env['mail.message'].sudo().search_count([
            ('model', '=', 'res.partner'),
            ('res_id', '=', self.id),
            ('body', 'ilike', summary),
        ], limit=1))

    def _license_reminder_users(self):
        self.ensure_one()
        buyer = self.buyer_id if 'buyer_id' in self._fields else self.env['res.users']
        if buyer and not buyer.share and buyer.active:
            return buyer
        if self.user_id and not self.user_id.share and self.user_id.active:
            return self.user_id
        return self._compliance_manager_users()

    @api.model
    def _compliance_manager_users(self):
        group = self.env.ref(
            'purchase_custom.group_vendor_compliance_manager',
            raise_if_not_found=False,
        )
        if not group:
            return self.env['res.users']
        return group.user_ids.filtered(lambda user: user.active and not user.share)
