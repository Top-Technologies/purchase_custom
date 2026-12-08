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
        ('active', 'Active'),
        ('under_review', 'Under Review'),
        ('expired', 'Expired'),
        ('blocked', 'Blocked'),
    ]
    LICENSE_STATUS_SELECTION = [
        ('valid', 'Valid'),
        ('expiring_soon', 'Expiring Soon'),
        ('expired', 'Expired'),
        ('no_license', 'No License'),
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
    vendor_status = fields.Selection(
        selection=VENDOR_STATUS_SELECTION,
        string='Vendor Status',
        compute='_compute_vendor_status',
        store=True,
        readonly=False,
        default='active',
        required=True,
        tracking=True,
        index=True,
    )
    license_status = fields.Selection(
        selection=LICENSE_STATUS_SELECTION,
        string='License Status',
        compute='_compute_license_status',
        store=True,
    )
    can_edit_vendor_status = fields.Boolean(compute='_compute_can_edit_vendor_status')

    _license_number_company_uniq = models.UniqueIndex(
        '(license_number, COALESCE(company_id, 0)) WHERE license_number IS NOT NULL',
        'License Number must be unique per company.',
    )

    @api.depends('license_expiry_date')
    def _compute_license_status(self):
        today = fields.Date.context_today(self)
        threshold = self._get_license_warning_days()
        for partner in self:
            partner.license_status = self._license_status_for_date(
                partner.license_expiry_date, today, threshold,
            )

    @api.depends('license_status')
    def _compute_vendor_status(self):
        for partner in self:
            current = partner.vendor_status or 'active'
            partner.vendor_status = self._vendor_status_for_license_status(
                partner.license_status, current,
            )

    def _compute_can_edit_vendor_status(self):
        allowed = self._is_vendor_compliance_manager()
        for partner in self:
            partner.can_edit_vendor_status = allowed

    @api.onchange('license_expiry_date')
    def _onchange_license_expiry_date_vendor_status(self):
        today = fields.Date.context_today(self)
        threshold = self._get_license_warning_days()
        for partner in self:
            license_status = self._license_status_for_date(
                partner.license_expiry_date, today, threshold,
            )
            target = self._vendor_status_for_license_status(
                license_status, partner.vendor_status,
            )
            if target and target != partner.vendor_status:
                partner.vendor_status = target

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            vals = dict(vals)
            if 'license_number' in vals:
                vals['license_number'] = self._normalize_license_number(vals.get('license_number'))
            if vals.get('vendor_status') and vals['vendor_status'] != 'active':
                self._check_vendor_status_access()
            prepared.append(vals)
        partners = super().create(prepared)
        partners.filtered('license_expiry_date')._sync_vendor_status_from_license()
        return partners

    def write(self, vals):
        vals = dict(vals)
        if 'license_number' in vals:
            vals['license_number'] = self._normalize_license_number(vals.get('license_number'))
        if 'vendor_status' in vals and any(partner.vendor_status != vals['vendor_status'] for partner in self):
            self._check_vendor_status_access()
        result = super().write(vals)
        if 'license_expiry_date' in vals and not self.env.context.get('skip_vendor_status_sync'):
            self._sync_vendor_status_from_license()
        return result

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
    def _check_vendor_status_access(self):
        if self._is_vendor_compliance_manager():
            return
        raise AccessError(_(
            'Only a Vendor Compliance Manager or a Purchase Administrator can change Vendor Status.'
        ))

    @api.model
    def _vendor_status_for_license_status(self, license_status, current_vendor_status):
        if current_vendor_status == 'blocked':
            return current_vendor_status
        if license_status == 'expired':
            return 'expired'
        if license_status == 'expiring_soon':
            return 'under_review'
        if license_status == 'valid' and current_vendor_status in ('expired', 'under_review'):
            return 'active'
        if license_status == 'no_license' and current_vendor_status == 'expired':
            return 'active'
        return current_vendor_status

    @api.model
    def _sync_vendor_status_on_upgrade(self):
        partners = self.search([('license_expiry_date', '!=', False)])
        partners._recompute_license_status()

    def _sync_vendor_status_from_license(self):
        today = fields.Date.context_today(self)
        threshold = self._get_license_warning_days()
        for partner in self.filtered('id'):
            license_status = self._license_status_for_date(
                partner.license_expiry_date, today, threshold,
            )
            target = self._vendor_status_for_license_status(
                license_status, partner.vendor_status,
            )
            if target and target != partner.vendor_status:
                partner.sudo().with_context(skip_vendor_status_sync=True).write({
                    'vendor_status': target,
                })

    def _recompute_license_status(self):
        partners = self.filtered('id')
        if not partners:
            return
        partners.invalidate_recordset(['license_status'])
        self.env.add_to_compute(self._fields['license_status'], partners)
        partners.flush_recordset(['license_status'])
        partners._sync_vendor_status_from_license()

    @api.model
    def _cron_vendor_license_reminders(self):
        vendors = self.search([
            ('supplier_rank', '>', 0),
            ('license_expiry_date', '!=', False),
        ])
        vendors._recompute_license_status()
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
