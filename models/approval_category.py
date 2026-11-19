from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ApprovalCategory(models.Model):
    _inherit = 'approval.category'

    approval_type = fields.Selection(selection_add=[('store', 'Store Request')])

    @api.onchange('approval_type')
    def _onchange_approval_type(self):
        super()._onchange_approval_type()
        if self.approval_type == 'store':
            self.has_product = 'required'
            self.has_quantity = 'required'

    @api.constrains('approval_type', 'has_product', 'has_quantity')
    def _check_purchase_requires_products(self):
        for category in self:
            if category.approval_type not in ('purchase', 'store'):
                continue
            if category.has_product != 'required' or category.has_quantity != 'required':
                raise ValidationError(_(
                    'A store request and a purchase approval must require products and quantities.'
                ))
