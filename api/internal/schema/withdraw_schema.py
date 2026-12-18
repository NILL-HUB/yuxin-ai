from marshmallow import Schema, fields
from wtforms import Form, StringField
from wtforms.validators import DataRequired, Length


class WithdrawCreateReq(Form):
    amount = StringField("amount", validators=[DataRequired()])
    account_name = StringField("account_name", validators=[DataRequired()])
    bank_card_no = StringField("bank_card_no", validators=[DataRequired()])
    bank_name = StringField("bank_name", validators=[DataRequired()])
    phone = StringField("phone", validators=[DataRequired()])


class WithdrawResp(Schema):
    id = fields.String()
    account_id = fields.String()
    amount = fields.Float()
    status = fields.String()
    review_note = fields.String()
    payout_note = fields.String()
    account_name = fields.String()
    bank_name = fields.String()
    bank_card_masked = fields.String()
    phone_masked = fields.String()
    created_at = fields.Integer(allow_none=True)


class WithdrawListResp(Schema):
    list = fields.List(fields.Nested(WithdrawResp))
    paginator = fields.Dict()


class WithdrawReviewReq(Form):
    note = StringField("note", validators=[Length(max=1024)])
    payout_note = StringField("payout_note", validators=[Length(max=256)])