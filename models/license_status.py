from odoo import _, api, fields, models
from odoo.exceptions import UserError


class PurchaseLicenseStatus(models.Model):
    _name = 'purchase.license.status'
    _description = 'License Status'
    _order = 'sequence, id'

    STANDARD_CODES = frozenset({'active', 'not_found', 'expired', 'cancelled', 'blocked'})

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, index=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    vendor_status = fields.Selection(
        selection=[
            ('inactive', 'Inactive'),
            ('active', 'Active'),
            ('under_review', 'Under Review'),
            ('expired', 'Expired'),
            ('blocked', 'Blocked'),
        ],
        string='Status Bar',
        required=True,
        help='Step shown on the vendor status bar when this license status is selected.',
    )
    color = fields.Selection(
        selection=[
            ('success', 'Green'),
            ('warning', 'Orange'),
            ('danger', 'Red'),
            ('muted', 'Gray'),
        ],
        string='Color',
        required=True,
        default='muted',
    )

    _code_unique = models.Constraint(
        'UNIQUE (code)',
        'The license status code must be unique.',
    )

    def write(self, vals):
        if vals.get('code'):
            protected = self.filtered(
                lambda status: status.code in self.STANDARD_CODES and status.code != vals['code']
            )
            if protected:
                raise UserError(_('The code of a standard license status cannot be changed.'))
        previous = {status.id: status.vendor_status for status in self} if 'vendor_status' in vals else {}
        result = super().write(vals)
        if previous:
            partners = self.env['res.partner'].with_context(active_test=False, skip_license_status_access=True)
            for status in self:
                old_status = previous.get(status.id)
                if old_status and old_status != status.vendor_status:
                    following = partners.search([
                        ('license_status_id', '=', status.id),
                        ('vendor_status', '=', old_status),
                    ])
                    if following:
                        following.write({'vendor_status': status.vendor_status})
        return result

    def unlink(self):
        protected = self.filtered(lambda status: status.code in self.STANDARD_CODES)
        if protected:
            raise UserError(_(
                'Standard license statuses cannot be deleted: %(names)s.',
                names=', '.join(protected.mapped('name')),
            ))
        return super().unlink()

    @api.model
    def _sync_standard_status_bar(self):
        mapping = {
            'active': ('active', 'success'),
            'not_found': ('blocked', 'danger'),
            'expired': ('expired', 'danger'),
            'cancelled': ('blocked', 'danger'),
            'blocked': ('blocked', 'danger'),
        }
        for code, (vendor_status, color) in mapping.items():
            status = self.search([('code', '=', code)], limit=1)
            if status and (status.vendor_status != vendor_status or status.color != color):
                status.write({'vendor_status': vendor_status, 'color': color})

    @api.onchange('vendor_status')
    def _onchange_vendor_status(self):
        colors = {
            'inactive': 'muted',
            'active': 'success',
            'under_review': 'warning',
            'expired': 'danger',
            'blocked': 'danger',
        }
        if self.vendor_status:
            self.color = colors[self.vendor_status]
