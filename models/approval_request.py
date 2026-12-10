from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError


class ApprovalRequest(models.Model):
    _inherit = 'approval.request'

    purchase_products_ready = fields.Boolean(compute='_compute_purchase_products_ready')
    store_approval_id = fields.Many2one(
        'approval.request',
        string='Store Request',
        copy=False,
        index=True,
        ondelete='set null',
    )
    request_order_id = fields.Many2one(
        'approval.request',
        string='Request Order',
        copy=False,
        index=True,
        ondelete='set null',
    )
    store_request_ids = fields.One2many(
        'approval.request',
        'request_order_id',
        string='Store Requests',
        copy=False,
    )
    store_request_count = fields.Integer(compute='_compute_store_request_count')
    warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Warehouse',
    )
    stock_location_id = fields.Many2one(
        'stock.location',
        string='Store Location',
        domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        help='Stock location whose on-hand quantity is checked.',
    )
    stock_location_dest_id = fields.Many2one(
        'stock.location',
        string='Destination Location',
        domain="[('usage', '=', 'internal'), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        help='Internal location that receives the goods when the store delivers them.',
    )
    store_availability = fields.Selection(
        selection=[
            ('pending', 'Pending'),
            ('available', 'Available'),
            ('partial', 'Partially Available'),
            ('out_of_stock', 'Out of Stock'),
        ],
        string='Availability',
        compute='_compute_store_availability',
    )
    store_picking_ids = fields.Many2many(
        'stock.picking',
        string='Internal Transfers',
        compute='_compute_store_documents',
    )
    store_picking_count = fields.Integer(compute='_compute_store_documents')
    store_purchase_request_ids = fields.Many2many(
        'approval.request',
        string='Purchase Requests',
        compute='_compute_store_documents',
    )
    store_purchase_request_count = fields.Integer(compute='_compute_store_documents')
    show_store_deliver_button = fields.Boolean(compute='_compute_store_followup')
    show_store_purchase_button = fields.Boolean(compute='_compute_store_followup')

    @api.onchange('category_id')
    def _onchange_store_category(self):
        if self.category_id.approval_type != 'store' or self.warehouse_id:
            return
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        self.warehouse_id = warehouse
        self.stock_location_id = warehouse.lot_stock_id

    @api.onchange('warehouse_id')
    def _onchange_store_warehouse_id(self):
        if self.category_id.approval_type == 'store' and self.warehouse_id:
            self.stock_location_id = self.warehouse_id.lot_stock_id

    @api.depends('approval_type', 'product_line_ids.product_id', 'product_line_ids.quantity')
    def _compute_purchase_products_ready(self):
        for request in self:
            if request.approval_type not in ('purchase', 'store', 'request_order'):
                request.purchase_products_ready = True
                continue
            lines = request.product_line_ids
            request.purchase_products_ready = bool(lines) and all(
                line.product_id and line.quantity > 0 for line in lines
            )

    @api.depends('approval_type', 'product_line_ids.availability')
    def _compute_store_availability(self):
        for request in self:
            if request.approval_type != 'store':
                request.store_availability = False
                continue
            statuses = set(request.product_line_ids.mapped('availability'))
            if not statuses or statuses == {'pending'}:
                request.store_availability = 'pending'
            elif statuses == {'available'}:
                request.store_availability = 'available'
            elif statuses == {'out_of_stock'}:
                request.store_availability = 'out_of_stock'
            else:
                request.store_availability = 'partial'

    @api.depends('product_line_ids.picking_id', 'product_line_ids.purchase_request_id')
    def _compute_store_documents(self):
        for request in self:
            request.store_picking_ids = request.product_line_ids.picking_id
            request.store_picking_count = len(request.store_picking_ids)
            request.store_purchase_request_ids = request.product_line_ids.purchase_request_id
            request.store_purchase_request_count = len(request.store_purchase_request_ids)

    @api.depends(
        'approval_type',
        'request_status',
        'product_line_ids.availability',
        'product_line_ids.picking_id.state',
        'product_line_ids.purchase_request_id.request_status',
    )
    def _compute_store_followup(self):
        for request in self:
            ready = request.approval_type == 'store' and request.request_status == 'approved'
            request.show_store_deliver_button = ready and any(
                line.availability == 'available' and not line._has_open_picking()
                for line in request.product_line_ids
            )
            request.show_store_purchase_button = ready and any(
                line.availability == 'out_of_stock' and not line._has_open_purchase_request()
                for line in request.product_line_ids
            )

    @api.depends('store_request_ids')
    def _compute_store_request_count(self):
        for request in self:
            request.store_request_count = len(request.store_request_ids)

    def _compute_request_status(self):
        if self.env.context.get('skip_request_order_store'):
            return super()._compute_request_status()
        previous = {request.id: request.request_status for request in self}
        super()._compute_request_status()
        approved = self.filtered(lambda request: (
            request.approval_type == 'request_order'
            and previous.get(request.id) != 'approved'
            and request.request_status == 'approved'
            and not request.store_request_ids
        ))
        if approved:
            approved.with_context(skip_request_order_store=True)._create_store_request_from_order()

    def action_confirm(self):
        self.filtered(
            lambda request: request.approval_type in ('purchase', 'store', 'request_order')
        )._check_request_products()
        return super().action_confirm()

    def action_approve(self, approver=None):
        orders = self.filtered(lambda request: request.approval_type == 'request_order')
        self.filtered(
            lambda request: request.approval_type in ('purchase', 'store', 'request_order')
        )._check_request_products()
        result = super().action_approve(approver)
        if len(self) == 1 and orders.store_request_ids:
            return self._action_open_documents(orders.store_request_ids, _('Store Request'))
        return result

    def _action_force_approval(self):
        orders = self.filtered(lambda request: request.approval_type == 'request_order')
        result = super()._action_force_approval()
        if len(self) == 1 and orders.store_request_ids:
            return self._action_open_documents(orders.store_request_ids, _('Store Request'))
        return result

    def action_create_purchase_orders(self):
        purchase_requests = self.filtered(lambda request: request.approval_type == 'purchase')
        if not purchase_requests:
            raise UserError(_('Select approved purchase requests.'))
        not_approved = purchase_requests.filtered(lambda request: request.request_status != 'approved')
        if not_approved:
            raise UserError(_(
                'Approve these purchase requests before creating an RFQ: %(requests)s.',
                requests=', '.join(not_approved.mapped('display_name')),
            ))
        already_ordered = purchase_requests.filtered('purchase_order_count')
        if already_ordered:
            raise UserError(_(
                'These purchase requests already have an RFQ: %(requests)s.',
                requests=', '.join(already_ordered.mapped('display_name')),
            ))
        purchase_requests._check_request_products()
        purchase_requests.product_line_ids._check_products_vendor()
        self.env['purchase.order']._check_partners_not_blocked(purchase_requests._purchase_request_vendors())
        created = self.env['purchase.order']
        for request in purchase_requests:
            request._create_purchase_orders()
            request._log_po_creation_to_chatter()
            orders = request.product_line_ids.purchase_order_line_id.order_id
            orders._append_purchase_request_ref(request.name)
            created |= orders
            self.env.flush_all()
        if len(self) > 1 and created:
            return self._action_open_documents(created, _('Requests for Quotation'))
        return True

    def _purchase_request_vendors(self):
        vendors = self.env['res.partner']
        for line in self.product_line_ids:
            seller = line.seller_id
            if seller:
                vendors |= seller.partner_id
        return vendors

    def action_deliver_from_store(self):
        self.ensure_one()
        self._check_store_ready()
        if not self.env.user.has_group('stock.group_stock_user'):
            raise UserError(_('Inventory access is required to deliver products from the store.'))
        lines = self.product_line_ids.filtered(
            lambda line: line.availability == 'available' and not line._has_open_picking()
        )
        if not lines:
            raise UserError(_('There is no available product left to deliver from the store.'))
        if not self.stock_location_id or not self.stock_location_dest_id:
            raise UserError(_('Set the store location and the destination location before delivering.'))
        if self.stock_location_id == self.stock_location_dest_id:
            raise UserError(_('The store location and the destination location must be different.'))
        warehouse = self.warehouse_id
        picking_type = warehouse.int_type_id
        if not picking_type:
            raise UserError(_('Warehouse %s has no internal transfer operation.', warehouse.display_name))
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': self.stock_location_id.id,
            'location_dest_id': self.stock_location_dest_id.id,
            'origin': self.name,
            'move_ids': [
                Command.create({
                    'product_id': line.product_id.id,
                    'product_uom_qty': line.quantity,
                    'product_uom': line.product_uom_id.id,
                    'location_id': self.stock_location_id.id,
                    'location_dest_id': self.stock_location_dest_id.id,
                    'company_id': picking_type.company_id.id,
                })
                for line in lines
            ],
        })
        picking.action_confirm()
        picking.action_assign()
        lines.picking_id = picking
        self.message_post(body=_(
            'Internal transfer %(transfer)s created for the products available in the store.',
            transfer=picking.display_name,
        ))
        return self._action_open_documents(picking, _('Internal Transfer'))

    def action_create_store_purchase_request(self):
        self.ensure_one()
        self._check_store_ready()
        lines = self.product_line_ids.filtered(
            lambda line: line.availability == 'out_of_stock' and not line._has_open_purchase_request()
        )
        if not lines:
            raise UserError(_('There is no out-of-stock product left to purchase.'))
        category = self.env.ref('approvals_purchase.approval_category_data_rfq', raise_if_not_found=False)
        if not category:
            category = self.env['approval.category'].search([
                ('approval_type', '=', 'purchase'),
            ], limit=1)
        if not category:
            raise UserError(_('Configure a purchase approval category before creating a purchase request.'))
        approval = self.env['approval.request'].create({
            'category_id': category.id,
            'request_owner_id': self.request_owner_id.id,
            'store_approval_id': self.id,
            'reference': self.name,
            'reason': _(
                'Purchase request started from store request %(request)s because these products are out of stock.',
                request=self.name,
            ),
            'product_line_ids': [
                Command.create({
                    'product_id': line.product_id.id,
                    'description': line.description or line.product_id.display_name,
                    'quantity': line.quantity,
                    'product_uom_id': line.product_uom_id.id,
                })
                for line in lines
            ],
        })
        lines.purchase_request_id = approval
        if len(approval.approver_ids) >= (approval.approval_minimum or 1):
            try:
                approval.action_confirm()
            except UserError as error:
                approval.message_post(body=_(
                    'The purchase request was created and still needs to be submitted. %(reason)s',
                    reason=error,
                ))
        self.message_post(body=_(
            'Purchase request %(request)s started for the out-of-stock products.',
            request=approval.display_name,
        ))
        return self._action_open_documents(approval, _('Purchase Request'))

    def action_view_store_pickings(self):
        self.ensure_one()
        return self._action_open_documents(self.store_picking_ids, _('Internal Transfers'))

    def action_view_store_purchase_requests(self):
        self.ensure_one()
        return self._action_open_documents(self.store_purchase_request_ids, _('Purchase Requests'))

    def action_view_store_requests(self):
        self.ensure_one()
        return self._action_open_documents(self.store_request_ids, _('Store Request'))

    def _store_request_category(self):
        category = self.env.ref('purchase_custom.approval_category_store_request', raise_if_not_found=False)
        if not category:
            category = self.env['approval.category'].search([('approval_type', '=', 'store')], limit=1)
        if not category:
            raise UserError(_('Configure a store request category before approving a request order.'))
        return category

    def _create_store_request_from_order(self):
        for request in self:
            if request.store_request_ids or request.approval_type != 'request_order':
                continue
            request._check_request_products()
            category = request._store_request_category()
            company = request.company_id or self.env.company
            warehouse = self.env['stock.warehouse'].search([
                ('company_id', '=', company.id),
            ], limit=1)
            store_request = self.with_context(skip_request_order_store=True).create({
                'category_id': category.id,
                'request_owner_id': request.request_owner_id.id,
                'request_order_id': request.id,
                'reference': request.name,
                'reason': _(
                    'Store request started from request order %(request)s.',
                    request=request.name,
                ),
                'warehouse_id': warehouse.id,
                'stock_location_id': warehouse.lot_stock_id.id,
                'product_line_ids': [
                    Command.create({
                        'product_id': line.product_id.id,
                        'description': line.description or line.product_id.display_name,
                        'quantity': line.quantity,
                        'product_uom_id': line.product_uom_id.id,
                    })
                    for line in request.product_line_ids
                ],
            })
            if len(store_request.approver_ids) >= (store_request.approval_minimum or 1):
                try:
                    store_request.action_confirm()
                except UserError as error:
                    store_request.message_post(body=_(
                        'The store request was created and still needs to be submitted. %(reason)s',
                        reason=error,
                    ))
            request.message_post(body=_(
                'Store request %(request)s created from this request order.',
                request=store_request.display_name,
            ))

    def _check_request_products(self):
        for request in self:
            if not request.product_line_ids:
                raise UserError(_('Select at least one product before continuing this request.'))
            incomplete = request.product_line_ids.filtered(lambda line: not line.product_id or line.quantity <= 0)
            if incomplete:
                raise UserError(_('Every line needs a product and a quantity greater than zero.'))

    def _check_store_ready(self):
        self.ensure_one()
        if self.approval_type != 'store' or self.request_status != 'approved':
            raise UserError(_('Approve the store request before delivering or purchasing.'))

    def _action_open_documents(self, records, name):
        action = {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': records._name,
            'domain': [('id', 'in', records.ids)],
            'context': {'create': False},
        }
        if len(records) == 1:
            action.update({'view_mode': 'form', 'res_id': records.id})
        else:
            action['view_mode'] = 'list,form'
        return action
