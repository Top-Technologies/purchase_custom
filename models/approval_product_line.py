from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare


class ApprovalProductLine(models.Model):
    _inherit = 'approval.product.line'

    qty_on_hand = fields.Float(
        string='On Hand',
        compute='_compute_store_stock',
        digits='Product Unit',
    )
    qty_forecast = fields.Float(
        string='Forecasted',
        compute='_compute_store_stock',
        digits='Product Unit',
    )
    availability = fields.Selection(
        selection=[
            ('pending', 'Pending'),
            ('available', 'Available'),
            ('out_of_stock', 'Out of Stock'),
        ],
        string='Availability',
        compute='_compute_store_availability',
    )
    picking_id = fields.Many2one('stock.picking', string='Internal Transfer', copy=False)
    purchase_request_id = fields.Many2one(
        'approval.request',
        string='Purchase Request',
        copy=False,
    )

    def _get_purchase_order_values(self, vendor):
        values = super()._get_purchase_order_values(vendor)
        request_name = self.approval_request_id.name
        if request_name and request_name != 'New':
            values['purchase_request_ref'] = request_name
        return values

    @api.depends(
        'product_id',
        'product_uom_id',
        'approval_request_id.approval_type',
        'approval_request_id.stock_location_id',
    )
    def _compute_store_stock(self):
        for line in self:
            request = line.approval_request_id
            product = line.product_id
            location = request.stock_location_id
            if request.approval_type != 'store' or not product or not location or product.type != 'consu':
                line.qty_on_hand = 0.0
                line.qty_forecast = 0.0
                continue
            located = product.with_context(location=location.id)
            line.qty_on_hand = line._to_line_uom(located.qty_available)
            line.qty_forecast = line._to_line_uom(located.virtual_available)

    @api.depends(
        'product_id',
        'product_uom_id',
        'quantity',
        'qty_on_hand',
        'approval_request_id.stock_location_id',
        'approval_request_id.approval_type',
        'picking_id.state',
        'purchase_request_id.request_status',
    )
    def _compute_store_availability(self):
        for line in self:
            if line.approval_request_id.approval_type != 'store':
                line.availability = False
            elif line._has_open_picking():
                line.availability = 'available'
            elif line._has_open_purchase_request():
                line.availability = 'out_of_stock'
            elif not line.product_id or not line.approval_request_id.stock_location_id:
                line.availability = 'pending'
            elif line.product_id.type != 'consu':
                line.availability = 'out_of_stock'
            else:
                rounding = (line.product_uom_id or line.product_id.uom_id).rounding or 0.01
                in_stock = float_compare(line.qty_on_hand, line.quantity, precision_rounding=rounding) >= 0
                line.availability = 'available' if in_stock and line.quantity > 0 else 'out_of_stock'

    def _to_line_uom(self, quantity):
        self.ensure_one()
        product_uom = self.product_id.uom_id
        line_uom = self.product_uom_id or product_uom
        if not product_uom or not line_uom or product_uom == line_uom:
            return quantity
        return product_uom._compute_quantity(quantity, line_uom)

    def _has_open_picking(self):
        self.ensure_one()
        return bool(self.picking_id) and self.picking_id.state != 'cancel'

    def _has_open_purchase_request(self):
        self.ensure_one()
        request = self.purchase_request_id
        return bool(request) and request.request_status not in ('cancel', 'refused')
