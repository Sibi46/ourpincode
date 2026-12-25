from django import forms
from .models import Challenge, Question

class ChallengeForm(forms.ModelForm):
    class Meta:
        model = Challenge
        fields = ['title', 'description', 'answer_points', 'share_points', 'active']
        widgets = {'description': forms.Textarea(attrs={'rows': 3})}
    def clean_active(self):
        active = self.cleaned_data['active']
        if active and (not self.instance.pk or self.instance.questions.filter(active=True).count() < 2):
            raise forms.ValidationError('Add at least two active questions before publishing.')
        return active

class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ['text', 'option_a', 'option_b', 'option_c', 'option_d', 'correct_answer', 'active']
        widgets = {'text': forms.Textarea(attrs={'rows': 3})}
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.locked = bool(self.instance.pk and self.instance.attempts.exists())
        if self.locked:
            for name, field in self.fields.items():
                if name != 'active': field.disabled = True
    def clean(self):
        data = super().clean()
        values = [str(data.get('option_' + letter, '')).strip().casefold() for letter in 'abcd']
        if len(set(values)) != 4:
            raise forms.ValidationError('Provide four distinct answer options.')
        return data
